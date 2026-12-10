"""Queue/recovery integration using a real SQLite DB and fake external services."""
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import Session

from backend.app import main as api, schedule_worker as worker
from backend.app.database.base import Base
from backend.app.database.add_schedule_queue_fields import migrate
from backend.app.models.User import User
from backend.app.models.Task import Task
from backend.app.models.Schedule_Operation import ScheduleOperation
from backend.app.models.Scheduled_Blocks import Scheduled_Blocks
from backend.app.services import schedule_queue_service as queue, schedule_lock_service as locks
from backend.app.services import google_events_service as calendar
from backend.test.test_schedule_lock import FakeRedis
from backend.test.test_calendar_sync_recovery import Google


@pytest.fixture
def env(tmp_path, monkeypatch):
    engine = create_engine("sqlite:///" + (tmp_path / "queue.sqlite").as_posix())
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([User(id=i, name=f"User{i}", email=f"{i}@example.test", google_sub=str(i)) for i in (7, 8)])
        db.commit()
    redis = FakeRedis()
    google = Google()
    plan = Mock(return_value={"scheduled": [
        {"title": "A", "start": "2030-01-01T09:00:00", "end": "2030-01-01T10:00:00"},
        {"title": "B", "start": "2030-01-01T10:00:00", "end": "2030-01-01T11:00:00"},
    ], "unscheduled": []})
    monkeypatch.setattr(locks, "redis_client", redis)
    monkeypatch.setattr(queue, "redis_client", redis)
    monkeypatch.setattr(api, "get_session", lambda sid: {"user_id": int(sid), "credentials": {}} if sid else None)
    monkeypatch.setattr(api, "get_session_credentials", lambda request: None)
    monkeypatch.setattr(api, "schedule", plan)
    monkeypatch.setattr(api, "classify_titles", lambda titles: [{} for _ in titles])
    monkeypatch.setattr(calendar, "get_calendar_service", lambda creds: google)

    def enqueue(key="a", user=7, payload=None):
        with Session(engine) as db:
            return queue.enqueue_calendar_sync_task(
                db, user, "schedule_tasks_api", key, payload or {"tasks": []}, str(user),
            ).id

    def run(user=7):
        with Session(engine) as db:
            worker.run_user(db, user)

    def state(job):
        with Session(engine) as db:
            return queue.get_sync_job_status(db, db.get(ScheduleOperation, job))

    yield SimpleNamespace(engine=engine, redis=redis, google=google, plan=plan,
                          enqueue=enqueue, run=run, state=state)
    engine.dispose()


def ready(env, job):
    with Session(env.engine) as db:
        db.get(ScheduleOperation, job).next_attempt_at = queue.utcnow() - timedelta(seconds=1)
        db.commit()


def test_enqueue_deduplicates_and_worker_replays(env):
    job = env.enqueue()
    assert env.enqueue() == job
    env.plan.assert_not_called()
    env.run()
    env.run()  # duplicate delivery
    assert env.state(job)["status"] == "COMPLETED"
    assert env.state(job)["succeeded"] == 2
    assert env.google.insert_count == 2
    env.plan.assert_called_once()
    with pytest.raises(HTTPException):
        env.enqueue(payload={"tasks": [{"title": "changed"}]})


@pytest.mark.parametrize("operation_type,payload", [
    ("create_event_api", {"calendar": "primary", "date": "2030-01-01", "start": "09:00", "end": "10:00"}),
    ("confirm_tasks_api", {"decision": "yes", "structured_tasks": [],
                           "clarifyMessages": [{"id": 1, "role": "user", "content": "Plan it"}], "feedbackMessages": []}),
])
def test_other_scheduling_handlers_run_in_worker(env, monkeypatch, operation_type, payload):
    confirm = Mock(return_value={"status": "scheduled", "schedule": env.plan.return_value})
    monkeypatch.setattr(api, "handle_task_confirmation", confirm)
    with Session(env.engine) as db:
        job = queue.enqueue_calendar_sync_task(db, 7, operation_type, "other", payload, "7").id
    env.run()
    state = env.state(job)
    assert state["status"] == "COMPLETED"
    if operation_type == "confirm_tasks_api":
        assert confirm.call_args.kwargs["messages"][0].content == "Plan it"
        assert len(state["result"]["created_events"]) == 2
    else:
        assert state["result"]["event"]["id"] in env.google.saved


def test_partial_failure_blocks_later_same_user_but_not_other_users(env):
    first, second = env.enqueue("a"), env.enqueue("b")
    other = env.enqueue("c", user=8)
    env.google.fail_insert_number = 2
    env.run()
    assert env.state(first)["succeeded"] == 1
    assert env.state(first)["failed"] == 1
    assert env.state(first)["retry_count"] == 1
    env.run()  # retry is not due; B cannot jump A
    assert env.state(second)["status"] == "QUEUED"
    env.run(8)
    assert env.state(other)["status"] == "COMPLETED"
    ready(env, first)
    env.run()
    assert env.state(first)["status"] == "COMPLETED"
    assert env.state(second)["status"] == "QUEUED"
    env.run()
    assert env.state(second)["status"] == "COMPLETED"
    assert env.plan.call_count == 3  # no replanning of A


def test_lost_response_resumes_same_event_ids(env):
    job = env.enqueue()
    env.google.lose_response_number = 1
    env.run()
    assert len(env.google.saved) == 1
    # Unknown RuntimeError pauses; explicit retry resumes the existing draft.
    with Session(env.engine) as db:
        queue.retry_job(db, 7, job, "7")
    env.run()
    assert env.state(job)["status"] == "COMPLETED"
    assert env.google.insert_count == 2
    env.plan.assert_called_once()


def test_permanent_failure_pauses_until_explicit_retry(env):
    first, second = env.enqueue("a"), env.enqueue("b")
    env.google.get_error = 400
    env.run()
    env.run()
    assert env.state(first)["status"] == "FAILED"
    assert env.state(second)["blocked_by"] == first
    assert env.google.insert_count == 0
    env.enqueue("a")  # network resubmission is not an unlimited retry reset
    assert env.state(first)["status"] == "FAILED"
    env.google.get_error = None
    with Session(env.engine) as db:
        queue.retry_job(db, 7, first, "7")
    env.run()
    assert env.state(first)["status"] == "COMPLETED"


def test_transient_error_has_three_automatic_retries(env):
    job = env.enqueue()
    env.google.get_error = 503
    for _ in range(4):
        ready(env, job)
        env.run()
    assert env.state(job)["status"] == "FAILED"
    assert env.state(job)["retry_count"] == 4
    assert env.google.insert_count == 0


def test_scan_recovers_enqueue_gap_and_lost_notification(env, monkeypatch):
    monkeypatch.setattr(env.redis, "rpush", Mock(side_effect=queue.RedisError("offline")))
    job = env.enqueue()
    assert env.state(job)["status"] == "QUEUED"
    monkeypatch.setattr(env.redis, "rpush", lambda key, value: env.redis.queue.append((key, value)))
    with Session(env.engine) as db:
        queue.recover_pending_users(db)
    assert env.redis.queue == [(queue.QUEUE_NAME, "7")]
    env.redis.queue.clear()  # worker dies after popping; next scan must recover
    with Session(env.engine) as db:
        queue.recover_pending_users(db)
    assert env.redis.queue
    env.run()
    assert env.state(job)["status"] == "COMPLETED"


def test_crash_during_preparation_rolls_back_tasks_and_retries(env):
    job = env.enqueue()

    class Crash(BaseException):
        pass

    def crash(db):
        if any(isinstance(row, ScheduleOperation) and row.status == "PENDING_SYNC" for row in db.identity_map.values()):
            raise Crash()

    with Session(env.engine) as db:
        event.listen(db, "before_commit", crash)
        with pytest.raises(Crash):
            worker.run_user(db, 7)
    with Session(env.engine) as db:
        assert db.query(Task).count() == 0
    assert env.google.insert_count == 0
    assert env.state(job)["status"] == "PREPARING"
    env.run()
    assert env.state(job)["status"] == "COMPLETED"


def test_crash_after_google_before_completion_does_not_recreate(env):
    job = env.enqueue()

    class Crash(BaseException):
        pass

    def crash(db):
        if any(isinstance(row, ScheduleOperation) and row.status == "COMPLETED" for row in db.identity_map.values()):
            raise Crash()

    with Session(env.engine) as db:
        event.listen(db, "before_commit", crash)
        with pytest.raises(Crash):
            worker.run_user(db, 7)
    assert env.state(job)["status"] == "PENDING_SYNC"
    assert len(env.google.saved) == 2
    env.run()
    assert env.google.insert_count == 2
    assert env.state(job)["status"] == "COMPLETED"


def test_database_rejects_old_owner_even_if_redis_check_passes(env):
    job = env.enqueue()
    with Session(env.engine) as db:
        db.get(User, 7).schedule_owner = "new-owner"
        db.commit()
        db.get(ScheduleOperation, job).status = "COMPLETED"
        old_lease = SimpleNamespace(token="old-owner", check=lambda: None)
        with pytest.raises(locks.LockLost):
            queue.commit_owned(db, 7, old_lease)
    assert env.state(job)["status"] == "QUEUED"


def test_lock_held_through_calendar_and_lost_owner_stops(env):
    job = env.enqueue()
    owners = []

    def pause():
        owners.append(env.redis.values["schedule:lock:user:7"])
        env.redis.values["schedule:lock:user:7"] = "replacement"

    env.google.before_insert = pause
    env.run()
    assert owners
    assert env.state(job)["status"] == "PENDING_SYNC"
    assert env.google.insert_count == 1  # in-flight call may finish, next one must stop
    assert env.redis.values["schedule:lock:user:7"] == "replacement"
    del env.redis.values["schedule:lock:user:7"]  # replacement's lease expires
    env.google.before_insert = lambda: None
    env.run()
    assert env.google.insert_count == 2
    assert env.state(job)["status"] == "COMPLETED"


def test_api_returns_202_and_status_retry_are_user_scoped(env):
    def database():
        with Session(env.engine) as db:
            yield db

    api.app.dependency_overrides[api.get_db] = database
    try:
        with TestClient(api.app) as client:
            client.cookies.set("session_id", "7")
            response = client.post("/scheduledtasks", json={"tasks": []}, headers={"Idempotency-Key": "http"})
            assert response.status_code == 202
            job = response.json()["job_id"]
            env.plan.assert_not_called()
            assert client.get(f"/api/jobs/{job}").json()["status"] == "QUEUED"
            client.cookies.set("session_id", "8")
            assert client.get(f"/api/jobs/{job}").status_code == 404
            assert client.post(f"/api/jobs/{job}/retry").status_code == 404
    finally:
        api.app.dependency_overrides.clear()


def test_migration_keeps_old_data_and_can_repeat():
    engine = create_engine("sqlite://")
    with engine.begin() as db:
        db.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))
        db.execute(text("CREATE TABLE schedule_blocks (id INTEGER PRIMARY KEY)"))
        db.execute(text("CREATE TABLE schedule_operations (id INTEGER PRIMARY KEY, user_id INTEGER, status VARCHAR)"))
        db.execute(text("INSERT INTO schedule_operations VALUES (1, 7, 'COMPLETED')"))
    migrate(engine)
    migrate(engine)
    with engine.connect() as db:
        assert db.execute(text("SELECT status, retry_count FROM schedule_operations")).one() == ("COMPLETED", 0)
        assert "schedule_owner" in {c["name"] for c in inspect(db).get_columns("users")}
    engine.dispose()


def test_cancel_failed_unblocks_next_and_cannot_retry(env):
    first, second = env.enqueue("cancel-a"), env.enqueue("cancel-b")
    env.plan.side_effect = ValueError("invalid deadline")
    env.run()
    assert env.state(first)["status"] == "FAILED"
    with Session(env.engine) as db:
        queue.cancel_job(db, 7, first)
        queue.cancel_job(db, 7, first)  # duplicate cancellation is idempotent
        with pytest.raises(HTTPException) as exc:
            queue.retry_job(db, 7, first, "7")
        assert exc.value.status_code == 409
    assert env.state(first)["status"] == "CANCELLED"
    assert env.state(second)["blocked_by"] is None
    assert env.enqueue("cancel-a") == first
    assert env.state(first)["status"] == "CANCELLED"
    env.plan.side_effect = None
    env.run()
    assert env.state(second)["status"] == "COMPLETED"


def test_cancel_rejects_active_and_other_user(env):
    job = env.enqueue("cancel-protected")
    with Session(env.engine) as db:
        with pytest.raises(HTTPException) as exc:
            queue.cancel_job(db, 8, job)
        assert exc.value.status_code == 404
        with pytest.raises(HTTPException) as exc:
            queue.cancel_job(db, 7, job)
        assert exc.value.status_code == 409
    assert env.state(job)["status"] == "QUEUED"


def test_cancel_preserves_partial_calendar_writes(env):
    job = env.enqueue("cancel-partial")
    env.google.fail_insert_number = 2
    env.run()
    assert env.state(job)["succeeded"] == 1
    with Session(env.engine) as db:
        db.get(ScheduleOperation, job).status = "PARTIAL_FAILED"
        db.commit()
        queue.cancel_job(db, 7, job)
    saved = dict(env.google.saved)
    env.run()
    assert env.google.saved == saved
    assert env.state(job)["succeeded"] == 1
    assert env.state(job)["status"] == "CANCELLED"
