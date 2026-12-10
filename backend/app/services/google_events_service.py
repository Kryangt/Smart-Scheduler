from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from backend.app.models.Action_Log import ActionLog  # noqa: F401
from backend.app.models.User import User  # noqa: F401
from backend.app.models.Task import Task
from backend.app.models.Scheduled_Blocks import Scheduled_Blocks

import json
def get_calendar_service(creds):
    return build("calendar", "v3", credentials=creds)


def _to_rfc3339(value):
    if value is None:
        return None
    if value.tzinfo is None:
        local_tz = datetime.now().astimezone().tzinfo
        value = value.replace(tzinfo=local_tz)
    return value.isoformat()


def get_events(creds, end_time=None):
    service = get_calendar_service(creds)

    selected_ids = []
    page_token = None

    while True:
        params = {"pageToken": page_token} if page_token else {}
        response = service.calendarList().list(**params).execute()

        selected_ids.extend(
            calendar["id"]
            for calendar in response.get("items", [])
            if calendar.get("selected")
        )
        page_token = response.get("nextPageToken")
        if not page_token:
            break

    all_events = []
    time_min = _to_rfc3339(datetime.now())

    for cid in selected_ids:
        page_token = None
        while True:
            params = {
                "calendarId": cid,
                "maxResults": 250,
                "singleEvents": True,
                "orderBy": "startTime",
                "timeMin": time_min,
            }

            if end_time:
                params["timeMax"] = _to_rfc3339(end_time)
            if page_token:
                params["pageToken"] = page_token


            response = service.events().list(**params).execute()
            all_events.extend(response.get("items", []))

            page_token = response.get("nextPageToken")
            if not page_token:
                break
    return {"events": all_events}


def _event_body(date, start, end, summary, timezone):
    return {
        "summary": summary or "AI Scheduled Task",
        "start": {
            "dateTime": f"{date}T{start}:00",
            "timeZone": timezone,
        },
        "end": {
            "dateTime": f"{date}T{end}:00",
            "timeZone": timezone,
        },
    }


def _persist_event_record(db, user, date, start, end, summary, estimated_duration):
    start_datetime = datetime.fromisoformat(f"{date}T{start}")
    end_datetime = datetime.fromisoformat(f"{date}T{end}")
    task_record = Task(
        user_id=user.id,
        title=summary,
        estimated_duration=estimated_duration,
        task_type="Not defined yet",
        priority=0,
        status="unfinished",
        created_time=datetime.now(),
        updated_time=datetime.now(),
        earlist_start_time=start_datetime,
        deadline=end_datetime,
    )
    db.add(task_record)
    scheduled_block = Scheduled_Blocks(
        user_id=user.id,
        # Let SQLAlchemy assign the foreign key at flush/commit so a schedule
        # can batch its inserts instead of flushing once for every task.
        task=task_record,
        start_time=start_datetime,
        end_time=end_datetime,
        status="scheduled",
        created_at=datetime.now(),
    )
    db.add(scheduled_block)
    return task_record, scheduled_block


def create_event(creds,user,db, *,calendar: str = "primary", date: str,start: str, end: str,summary: str = "AI Scheduled Task", estimated_duration: float = 0, calendar_service=None, commit: bool = True):
    service = calendar_service or get_calendar_service(creds)
    if summary is None:
        summary = "AI Scheduled Task"
    event = _event_body(date, start, end, summary)

    created_event = service.events().insert(
        calendarId=f"{calendar}",
        body=event
    ).execute()

    task_record, scheduled_block = _persist_event_record(
        db,
        user,
        date,
        start,
        end,
        summary,
        estimated_duration,
    )
    if commit:
        db.commit()
        db.refresh(task_record)
        db.refresh(scheduled_block)

    return created_event

"""
Enabled multiple requests --> Improve performance
Separete events requests into batches, and send each batch to google calendar
If failed, delete all previously successed scheduled events
If successed, commit all events to db
"""
def create_events_batch(creds, user, db, calendar, event_specs, *, commit=True):
    service = get_calendar_service(creds)
    timezone = service.calendars().get(calendarId = calendar or "primary").execute().get("timeZone")
    print(timezone)
    operation = getattr(db, "info", {}).get("preparing_schedule_operation")
    if operation is not None:
        return prepare_events(db, user, calendar, event_specs, operation, timezone)
    if not event_specs:
        return []

    responses = {}
    failures = {}
    

    def collect_response(request_id, response, exception):
        index = int(request_id)
        if exception is not None:
            failures[index] = exception
        else:
            responses[index] = response

    for chunk_start in range(0, len(event_specs), 1000):
        batch = service.new_batch_http_request()
        chunk = event_specs[chunk_start:chunk_start + 1000]
        for offset, spec in enumerate(chunk):
            index = chunk_start + offset
            batch.add(
                service.events().insert(
                    calendarId=calendar or "primary",
                    body=_event_body(
                        spec["date"],
                        spec["start"],
                        spec["end"],
                        spec.get("summary"),
                        timezone
                    ),
                ),
                callback=collect_response,
                request_id=str(index),
            )
        batch.execute()
        if failures:
            break

    def remove_created_google_events():
        for response in responses.values():
            event_id = response.get("id") if response else None
            if event_id:
                try:
                    service.events().delete(
                        calendarId=calendar or "primary",
                        eventId=event_id,
                    ).execute()
                except Exception:
                    pass

    if failures:
        remove_created_google_events()
        raise HTTPException(
            status_code=502,
            detail=f"Google Calendar failed to create {len(failures)} event(s)",
        )

    try:
        for index, spec in enumerate(event_specs):
            _persist_event_record(
                db,
                user,
                spec["date"],
                spec["start"],
                spec["end"],
                spec.get("summary") or "AI Scheduled Task",
                spec.get("estimated_duration", 0),
            )
        if commit:
            db.commit()
        else:
            # Validate inserts, but let the operation owner commit completion
            # and all task/block rows in the same transaction.
            db.flush()
    except Exception:
        db.rollback()
        remove_created_google_events()
        raise

    return [responses[index] for index in range(len(event_specs))]


def prepare_events(db, user, calendar_id, specs, operation, timezone):
    results = []
    for spec in specs:
        _, block = _persist_event_record(
            db, user, spec["date"], spec["start"], spec["end"],
            spec.get("summary") or "AI Scheduled Task", spec.get("estimated_duration", 0),
        )
        block.status = "pending_sync"
        event_id = uuid4().hex  # Valid Calendar base32hex characters, stable across retries.
        body = _event_body(spec["date"], spec["start"], spec["end"], spec.get("summary"), timezone)
        body["id"] = event_id
        body["extendedProperties"] = {"private": {
            "schedulerOperation": str(operation.id), "schedulerEvent": event_id,
        }}
        block.operation_id = operation.id
        block.google_calendar_id = calendar_id or "primary"
        block.google_event_id = event_id
        block.google_event_body = body
        block.sync_status = "PENDING_SYNC"
        results.append({"id": event_id})
    return results


def _instant(value):
    dt = datetime.fromisoformat(value["dateTime"].replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(value["timeZone"]))
    return dt


def _verify_event(item, event):
    expected = item.google_event_body
    try:
        matches = (
            event.get("id") == item.google_event_id
            and event.get("status") != "cancelled"
            and all(event.get("extendedProperties", {}).get("private", {}).get(k) == v
                    for k, v in expected["extendedProperties"]["private"].items())
            and event.get("summary") == expected["summary"]
            and _instant(event["start"]) == _instant(expected["start"])
            and _instant(event["end"]) == _instant(expected["end"])
        )
    except (KeyError, ValueError, TypeError):
        matches = False
    if not matches:
        raise HTTPException(409, "google_event_conflict")


def sync_operation(db, operation, creds, *, check=None, checkpoint=None):
    items = db.query(Scheduled_Blocks).filter_by(operation_id=operation.id).order_by(Scheduled_Blocks.id).all()
    if not items:
        return operation.response_json
    service = get_calendar_service(creds)
    responses = []
    for item in items:
        if check:
            check()
        try:
            try:
                event = service.events().get(calendarId=item.google_calendar_id, eventId=item.google_event_id).execute()
            except HttpError as exc:
                if exc.resp.status != 404:
                    raise  # Timeout, permission errors, etc. never mean absence.
                if check:
                    check()
                try:
                    event = service.events().insert(calendarId=item.google_calendar_id, body=item.google_event_body).execute()
                except HttpError as insert_error:
                    if insert_error.resp.status != 409:
                        raise
                    if check:
                        check()
                    event = service.events().get(calendarId=item.google_calendar_id, eventId=item.google_event_id).execute()
            _verify_event(item, event)
        except Exception:
            if checkpoint:
                item.sync_status = "FAILED"
                checkpoint()
            raise
        item.sync_status = "SYNCED"
        item.status = "scheduled"
        if checkpoint:
            checkpoint()
        responses.append(event)
    result = dict(operation.response_json)
    if "created_events" in result:
        result["created_events"] = responses
    elif "event" in result:
        result["event"] = responses[0]
    return result
