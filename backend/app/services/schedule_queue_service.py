"""Redis carries user notifications; PostgreSQL owns order and durable progress."""
import hashlib
import json
import logging
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func

from backend.app.models.User import User
from backend.app.models.Schedule_Operation import ScheduleOperation
from backend.app.models.Scheduled_Blocks import Scheduled_Blocks
from backend.app.services.redis_client_service import RedisError, redis_client
from backend.app.services.schedule_lock_service import LockLost, user_schedule_lock

QUEUE_NAME = "schedule:ready_users"
PAUSED_STATES = {"FAILED", "PARTIAL_FAILED"}
TERMINAL_STATES = {"COMPLETED", "CANCELLED"}
ACTIVE_STATES = {"QUEUED", "PREPARING", "PENDING_SYNC"}


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def lock_user(db, user_id):
    # Also serializes enqueue commits, so a later ID cannot become visible first.
    return db.query(User).filter_by(id=user_id).populate_existing().with_for_update().one()


def notify_user(user_id):
    try:
        redis_client.rpush(QUEUE_NAME, str(user_id))
    except RedisError:
        # The worker's scan recovers the commit -> enqueue crash/failure window.
        logging.getLogger(__name__).warning("Queue notification failed; database scan will recover it")


def enqueue_calendar_sync_task(db, user_id, operation_type, key, payload, session_id):
    if not key or len(key) > 128:
        raise HTTPException(400, "Idempotency-Key is required (maximum 128 characters)")
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    lock_user(db, user_id)
    operation = db.query(ScheduleOperation).filter_by(
        user_id=user_id, operation_type=operation_type, idempotency_key=key,
    ).first()
    if operation is None:
        operation = ScheduleOperation(
            user_id=user_id, operation_type=operation_type, idempotency_key=key,
            request_hash=digest, request_json=payload, session_id=session_id, status="QUEUED",
        )
        db.add(operation)
    elif operation.request_hash != digest:
        db.rollback()
        raise HTTPException(409, "idempotency_key_content_mismatch")
    elif operation.status not in TERMINAL_STATES:
        # Allows login again without storing OAuth credentials in the job payload.
        operation.session_id = session_id
    db.commit()
    if operation.status in ACTIVE_STATES:
        notify_user(user_id)
    return operation


def commit_owned(db, user_id, lease):
    # The row remains locked through flush/commit. A replacement worker claims
    # this same row, preventing the old owner from committing after takeover.
    with db.no_autoflush:
        user = lock_user(db, user_id)
        lease.check()
        if user.schedule_owner != lease.token:
            db.rollback()
            raise LockLost("Another worker owns this user's database writes")
        db.commit()


def get_sync_job_status(db, operation):
    counts = dict(db.query(Scheduled_Blocks.sync_status, func.count(Scheduled_Blocks.id))
                  .filter_by(operation_id=operation.id).group_by(Scheduled_Blocks.sync_status).all())
    total = sum(counts.values())
    blocked = db.query(ScheduleOperation.id).filter(
        ScheduleOperation.user_id == operation.user_id,
        ScheduleOperation.id < operation.id,
        ScheduleOperation.status.notin_(TERMINAL_STATES),
    ).order_by(ScheduleOperation.id).first()
    return {
        "job_id": operation.id, "status": operation.status,
        "status_url": f"/api/jobs/{operation.id}",
        "total": total, "succeeded": counts.get("SYNCED", 0),
        "failed": counts.get("FAILED", 0),
        "pending": total - counts.get("SYNCED", 0) - counts.get("FAILED", 0),
        "retry_count": operation.retry_count, "next_attempt_at": operation.next_attempt_at,
        "error": operation.last_error, "blocked_by": blocked[0] if blocked else None,
        "result": operation.response_json if operation.status == "COMPLETED" else None,
    }


def retry_job(db, user_id, job_id, session_id):
    lock_user(db, user_id)
    operation = db.query(ScheduleOperation).filter_by(id=job_id, user_id=user_id).first()
    if operation is None:
        db.rollback()
        raise HTTPException(404, "operation_not_found")
    if operation.status == "CANCELLED":
        db.rollback()
        raise HTTPException(409, "This submission was cancelled. Create a new submission instead.")
    if operation.status in PAUSED_STATES:
        operation.status = "PENDING_SYNC" if operation.response_json is not None else "QUEUED"
        operation.retry_count = 0
        operation.next_attempt_at = None
        operation.last_error = None
    operation.session_id = session_id
    db.commit()
    if operation.status in ACTIVE_STATES:
        notify_user(user_id)
    return operation


def recover_pending_users(db):
    # Check only the head operation: never bypass a paused/failed earlier job.
    heads = db.query(func.min(ScheduleOperation.id)).filter(
        ScheduleOperation.status.notin_(TERMINAL_STATES),
    ).group_by(ScheduleOperation.user_id)
    ready = db.query(ScheduleOperation).filter(
        ScheduleOperation.id.in_(heads), ScheduleOperation.status.in_(ACTIVE_STATES),
    ).all()
    for operation in ready:
        if operation.next_attempt_at is None or operation.next_attempt_at <= utcnow():
            notify_user(operation.user_id)


def cancel_job(db, user_id, job_id):
    # Do not race a worker or cancel in-flight external writes.
    with user_schedule_lock(user_id) as lease:
        user = lock_user(db, user_id)
        operation = db.query(ScheduleOperation).filter_by(id=job_id, user_id=user_id).populate_existing().first()
        if operation is None:
            db.rollback()
            raise HTTPException(404, "operation_not_found")
        if operation.status == "CANCELLED":
            db.rollback()
            return operation
        if operation.status not in PAUSED_STATES:
            db.rollback()
            raise HTTPException(409, "Only failed or partially failed submissions can be cancelled. Refresh the status and try again.")
        lease.check()
        user.schedule_owner = lease.token
        operation.status = "CANCELLED"
        operation.next_attempt_at = None
        db.flush()  # Persist ownership before refreshing the locked user.
        commit_owned(db, user_id, lease)
    # Keep the operation and any existing calendar writes for audit/reconciliation.
    notify_user(user_id)
    return operation
