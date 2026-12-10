"""Run with: python -m backend.app.schedule_worker (one or more processes)."""
import json
import logging
import random
import time
from datetime import timedelta

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from googleapiclient.errors import HttpError
from starlette.requests import Request

from backend.app import main as api  # Register the same validated route handlers.
from backend.app.database.connection import get_session_local
from backend.app.models.Schedule_Operation import ScheduleOperation
from backend.app.models.Scheduled_Blocks import Scheduled_Blocks
from backend.app.services.google_events_service import sync_operation
from backend.app.services.idempotency_service import SCHEDULE_HANDLERS
from backend.app.services.redis_client_service import RedisError, redis_client
from backend.app.services.schedule_lock_service import LockLost, user_schedule_lock
from backend.app.services.schedule_queue_service import (
    ACTIVE_STATES, TERMINAL_STATES, QUEUE_NAME, commit_owned, lock_user, notify_user,
    recover_pending_users, utcnow,
)

MAX_RETRIES = 3
SCAN_INTERVAL_SECONDS = 2
logger = logging.getLogger(__name__)


def retryable(exc):
    if isinstance(exc, HttpError):
        if exc.resp.status == 429 or 500 <= exc.resp.status < 600:
            return True
        if exc.resp.status == 403:
            try:
                errors = json.loads(exc.content).get("error", {}).get("errors", [])
                return any(e.get("reason") in {"rateLimitExceeded", "userRateLimitExceeded"} for e in errors)
            except (ValueError, AttributeError):
                return False
        return False
    return isinstance(exc, (TimeoutError, ConnectionError, OSError))


def job_request(operation):
    # Reuse the existing handlers and session credential loader; no OAuth tokens
    # are copied into operation rows or queue messages.
    return Request({"type": "http", "headers": [
        (b"cookie", f"session_id={operation.session_id or ''}".encode()),
    ]})


def run_user(db, user_id):
    try:
        with user_schedule_lock(user_id) as lease:
            user = lock_user(db, user_id)
            lease.check()
            operation = db.query(ScheduleOperation).filter(
                ScheduleOperation.user_id == user_id, ScheduleOperation.status.notin_(TERMINAL_STATES),
            ).order_by(ScheduleOperation.id).first()
            if (operation is None or operation.status not in ACTIVE_STATES
                    or (operation.next_attempt_at and operation.next_attempt_at > utcnow())):
                db.rollback()
                return
            user.schedule_owner = lease.token #mark which worker is working on this user
            db.commit()
            operation_id = operation.id

            try:
                request = job_request(operation)
                session = api.get_session_data(request)
                if session.get("user_id") != user_id:
                    raise HTTPException(401, "Session does not belong to this user")
                creds = api.get_session_credentials(request)
                if operation.status in {"QUEUED", "PREPARING"}:
                    if operation.request_json is None:
                        raise HTTPException(409, "Legacy operation has no saved request; reconcile it first")
                    operation.status = "PREPARING"
                    commit_owned(db, user_id, lease)
                    function, payload_model = SCHEDULE_HANDLERS[operation.operation_type]
                    db.info["preparing_schedule_operation"] = operation
                    try:
                        lease.check()
                        operation.response_json = jsonable_encoder(function(
                            request=request, payload=payload_model.model_validate(operation.request_json),
                            user=user, db=db,
                        ))
                    finally:
                        db.info.pop("preparing_schedule_operation", None)
                    operation.status = "PENDING_SYNC"
                    commit_owned(db, user_id, lease) #why do we need to use this function to check again instead of directly commit?

                result = sync_operation(
                    db, operation, creds, check=lease.check,
                    checkpoint=lambda: commit_owned(db, user_id, lease),
                )
                operation.response_json = jsonable_encoder(result)
                operation.status = "COMPLETED"
                operation.last_error = None
                operation.next_attempt_at = None
                commit_owned(db, user_id, lease)
                notify_user(user_id)  # Only now may the next operation proceed.
            except (LockLost, RedisError):
                db.rollback()  # A replacement resumes the durable state.
            except Exception as exc:
                db.rollback()
                operation = db.get(ScheduleOperation, operation_id)
                operation.retry_count += 1
                status_code = exc.resp.status if isinstance(exc, HttpError) else getattr(exc, "status_code", None)
                # Do not persist raw exception strings (may contain API URLs or credentials).
                operation.last_error = {
                    "type": type(exc).__name__, "status_code": status_code,
                    "message": str(exc.detail) if isinstance(exc, HTTPException)
                    else f"Scheduling step failed ({status_code or type(exc).__name__}); retry after resolving the error.",
                }
                if retryable(exc) and operation.retry_count <= MAX_RETRIES:
                    delay = 2 ** (operation.retry_count - 1) + random.uniform(0, 1) #set up when to retry
                    operation.next_attempt_at = utcnow() + timedelta(seconds=delay)
                else:
                    succeeded = db.query(Scheduled_Blocks).filter_by(
                        operation_id=operation_id, sync_status="SYNCED",
                    ).count()
                    operation.status = "PARTIAL_FAILED" if succeeded else "FAILED"
                    operation.next_attempt_at = None
                commit_owned(db, user_id, lease)
    except LockLost:
        db.rollback()
    except HTTPException as exc:
        db.rollback()
        if exc.detail != "schedule_busy":
            raise
        # The periodic scan will retry this user; do not spin on the busy lock.


def main():
    logging.basicConfig(level=logging.INFO)
    session_factory = get_session_local()
    next_scan = 0
    while True:
        try:
            if time.monotonic() >= next_scan:
                with session_factory() as db:
                    recover_pending_users(db)
                next_scan = time.monotonic() + SCAN_INTERVAL_SECONDS
            item = redis_client.blpop(QUEUE_NAME, timeout=2)
            if item:
                with session_factory() as db:
                    run_user(db, int(item[1]))
        except Exception as exc:
            logger.warning("Worker iteration failed (%s); retrying", type(exc).__name__)
            time.sleep(2)


if __name__ == "__main__":
    main()
