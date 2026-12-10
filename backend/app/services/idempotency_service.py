"""Prepare locally, reconcile Google, then atomically mark synchronization complete."""
import hashlib
import inspect
import json
from functools import wraps

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError

from backend.app.models.Schedule_Operation import ScheduleOperation

SCHEDULE_HANDLERS = {}


def execute_operation(db, user_id, operation_type, key, payload, execute, sync=None):
    if not key or len(key) > 128:
        raise HTTPException(400, "Idempotency-Key is required (maximum 128 characters)")
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    query = db.query(ScheduleOperation).filter_by(
        user_id=user_id, operation_type=operation_type, idempotency_key=key,
    )
    operation = query.first()
    if operation is None:
        operation = ScheduleOperation(user_id=user_id, operation_type=operation_type,
                                      idempotency_key=key, request_hash=digest, status="PREPARING")
        db.add(operation)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            operation = query.one()

    if operation.request_hash != digest:
        raise HTTPException(409, "idempotency_key_content_mismatch")
    if operation.status == "COMPLETED":
        return operation.response_json
    if operation.status not in ("PREPARING", "PENDING_SYNC"):
        raise HTTPException(409, f"operation_{operation.status.lower()}")

    try:
        if operation.status == "PREPARING":
            db.info["preparing_schedule_operation"] = operation
            try:
                operation.response_json = jsonable_encoder(execute())
            finally:
                db.info.pop("preparing_schedule_operation", None)
            operation.status = "PENDING_SYNC"
            # Tasks, blocks, stable event IDs, body, and draft response persist
            # together BEFORE any Google creation request is issued.
            db.commit()
        result = jsonable_encoder(sync(operation) if sync else operation.response_json)
        operation.response_json = result
        operation.status = "COMPLETED"
        db.commit()  # SYNCED items/blocks and operation completion together.
        return result
    except Exception:
        db.rollback()  # Durable PREPARING/PENDING_SYNC state remains retryable.
        raise


def idempotent_schedule(function):
    signature = inspect.signature(function)
    SCHEDULE_HANDLERS[function.__name__] = (function, signature.parameters["payload"].annotation)

    @wraps(function)
    def wrapped(*args, **kwargs):
        values = signature.bind(*args, **kwargs).arguments
        payload = values["payload"]
        if getattr(payload, "decision", None) == "no":
            return function(*args, **kwargs)
        from backend.app.services.schedule_queue_service import enqueue_calendar_sync_task, get_sync_job_status
        operation = enqueue_calendar_sync_task(
            values["db"], values["user"].id, function.__name__,
            values["request"].headers.get("Idempotency-Key"),
            payload.model_dump(mode="json"), values["request"].cookies.get("session_id"),
        )
        if operation.status == "COMPLETED":
            return operation.response_json
        return JSONResponse(status_code=202, content=jsonable_encoder(get_sync_job_status(values["db"], operation)))
    return wrapped
