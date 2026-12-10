import copy
from types import SimpleNamespace
from unittest.mock import Mock

import httplib2
import pytest
from fastapi import HTTPException
from googleapiclient.errors import HttpError
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from backend.app import main as api
from backend.app.database.base import Base
from backend.app.models.User import User
from backend.app.models.Task import Task
from backend.app.models.Scheduled_Blocks import Scheduled_Blocks
from backend.app.models.Schedule_Operation import ScheduleOperation
from backend.app.services import google_events_service as calendar
from backend.app.services import schedule_lock_service as locks
from backend.test.test_schedule_lock import FakeRedis
from backend.app.services.idempotency_service import execute_operation


def http_error(code):
    return HttpError(httplib2.Response({"status": str(code)}), b"{}")


class Request:
    def __init__(self, action):
        self.action = action
    def execute(self):
        return self.action()


class Google:
    def __init__(self):
        self.saved = {}
        self.insert_count = 0
        self.get_error = None
        self.fail_insert_number = None
        self.lose_response_number = None
        self.before_insert = lambda: None
    def events(self):
        return self
    def get(self, calendarId, eventId):
        def action():
            if self.get_error:
                raise http_error(self.get_error)
            if eventId not in self.saved:
                raise http_error(404)
            return copy.deepcopy(self.saved[eventId])
        return Request(action)
    def insert(self, calendarId, body):
        def action():
            self.before_insert()
            self.insert_count += 1
            if self.insert_count == self.fail_insert_number:
                raise http_error(503)
            self.saved[body["id"]] = copy.deepcopy(body)
            if self.insert_count == self.lose_response_number:
                raise RuntimeError("response lost after creation")
            return copy.deepcopy(body)
        return Request(action)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + (tmp_path / "recovery.sqlite").as_posix())
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(User(id=7, name="Test", email="test@example.test", google_sub="test"))
        db.commit()
    google = Google()
    monkeypatch.setattr(locks, "redis_client", FakeRedis())
    monkeypatch.setattr(api, "get_session_credentials", lambda request: None)
    monkeypatch.setattr(calendar, "get_calendar_service", lambda creds: google)
    monkeypatch.setattr(api, "classify_titles", lambda titles: [{} for _ in titles])
    plan = Mock(return_value={"scheduled": [
        {"title": "A", "start": "2030-01-01T09:00:00", "end": "2030-01-01T10:00:00"},
        {"title": "B", "start": "2030-01-01T10:00:00", "end": "2030-01-01T11:00:00"},
    ], "unscheduled": []})
    monkeypatch.setattr(api, "schedule", plan)
    def invoke(before_commit=None):
        with Session(engine) as db:
            if before_commit:
                event.listen(db, "before_commit", before_commit)
            return execute_operation(
                db, 7, "schedule_tasks_api", "recovery", {"tasks": []},
                lambda: api.schedule_tasks_api.__wrapped__(
                    SimpleNamespace(), api.ScheduleRequest(tasks=[]), db.get(User, 7), db,
                ), sync=lambda operation: calendar.sync_operation(db, operation, None),
            )
    yield engine, google, plan, invoke
    engine.dispose()


def assert_pending(engine):
    with Session(engine) as db:
        assert db.query(Task).count() == 2
        assert {b.status for b in db.query(Scheduled_Blocks)} == {"pending_sync"}
        assert {b.sync_status for b in db.query(Scheduled_Blocks)} == {"PENDING_SYNC"}
        assert db.query(ScheduleOperation).one().status == "PENDING_SYNC"


def assert_complete(engine):
    with Session(engine) as db:
        assert db.query(Task).count() == 2
        assert {b.status for b in db.query(Scheduled_Blocks)} == {"scheduled"}
        assert {b.sync_status for b in db.query(Scheduled_Blocks)} == {"SYNCED"}
        assert db.query(ScheduleOperation).one().status == "COMPLETED"


def test_persist_before_google_and_completed_replay(setup):
    engine, google, plan, invoke = setup
    google.before_insert = lambda: assert_pending(engine)
    result = invoke()
    assert invoke() == result
    assert google.insert_count == 2
    plan.assert_called_once()
    assert_complete(engine)


def test_lost_google_response_reconciles_without_duplicate(setup):
    engine, google, plan, invoke = setup
    google.lose_response_number = 1
    with pytest.raises(RuntimeError):
        invoke()
    assert_pending(engine)
    invoke()
    assert google.insert_count == 2
    assert len(google.saved) == 2
    plan.assert_called_once()
    assert_complete(engine)


def test_partial_batch_only_creates_missing_event(setup):
    engine, google, plan, invoke = setup
    google.fail_insert_number = 2
    with pytest.raises(HttpError):
        invoke()
    first_ids = set(google.saved)
    assert_pending(engine)
    invoke()
    assert first_ids < set(google.saved)
    assert google.insert_count == 3  # one successful first event, one failed attempt, retry second
    plan.assert_called_once()
    assert_complete(engine)


def test_preparation_commit_failure_leaves_no_half_plan(setup):
    engine, google, plan, invoke = setup
    def fail(db):
        if any(isinstance(o, ScheduleOperation) and o.status == "PENDING_SYNC" for o in db.identity_map.values()):
            raise RuntimeError("prepare commit failed")
    with pytest.raises(RuntimeError):
        invoke(fail)
    with Session(engine) as db:
        assert db.query(Task).count() == 0
        assert db.query(Scheduled_Blocks).count() == 0
        assert db.query(ScheduleOperation).one().status == "PREPARING"
    assert google.insert_count == 0
    invoke()
    assert_complete(engine)


def test_final_commit_failure_recovers_existing_google_events(setup):
    engine, google, plan, invoke = setup
    def fail(db):
        if any(isinstance(o, ScheduleOperation) and o.status == "COMPLETED" for o in db.identity_map.values()):
            assert_pending(engine)
            raise RuntimeError("completion commit failed")
    with pytest.raises(RuntimeError):
        invoke(fail)
    assert_pending(engine)
    assert len(google.saved) == 2
    invoke()
    assert google.insert_count == 2
    plan.assert_called_once()
    assert_complete(engine)


@pytest.mark.parametrize("code", [403, 410, 429, 503])
def test_failed_lookup_does_not_create(code, setup):
    engine, google, plan, invoke = setup
    google.get_error = code
    with pytest.raises(HttpError):
        invoke()
    assert_pending(engine)
    assert google.insert_count == 0


def test_external_change_is_not_silently_completed(setup):
    engine, google, plan, invoke = setup
    google.lose_response_number = 1
    with pytest.raises(RuntimeError):
        invoke()
    next(iter(google.saved.values()))["summary"] = "Changed externally"
    with pytest.raises(HTTPException) as error:
        invoke()
    assert error.value.detail == "google_event_conflict"
    assert_pending(engine)
    assert google.insert_count == 1
