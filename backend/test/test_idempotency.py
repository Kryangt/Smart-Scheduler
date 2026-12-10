from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from backend.app.database.base import Base
from backend.app.models.Schedule_Operation import ScheduleOperation
from backend.app.services.idempotency_service import execute_operation


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    from backend.app import main  # register models
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def test_completed_replay_executes_once(db):
    execute = Mock(return_value={"created_events": [{"id": "event-1"}]})
    first = execute_operation(db, 1, "schedule", "key", {"tasks": [1]}, execute)
    second = execute_operation(db, 1, "schedule", "key", {"tasks": [1]}, execute)
    assert first == second
    execute.assert_called_once()


def test_same_key_different_payload_rejected(db):
    execute_operation(db, 1, "schedule", "key", {"tasks": [1]}, lambda: {})
    with pytest.raises(HTTPException) as error:
        execute_operation(db, 1, "schedule", "key", {"tasks": [2]}, lambda: pytest.fail())
    assert error.value.detail == "idempotency_key_content_mismatch"


def test_users_are_isolated(db):
    execute = Mock(return_value={})
    for user in [1, 2]:
        execute_operation(db, user, "schedule", "key", {}, execute)
    assert execute.call_count == 2


def test_preparation_failure_is_retryable(db):
    execute = Mock(side_effect=[RuntimeError("preparation failed"), {"ok": True}])
    with pytest.raises(RuntimeError):
        execute_operation(db, 1, "schedule", "key", {}, execute)
    assert db.query(ScheduleOperation).one().status == "PREPARING"
    assert execute_operation(db, 1, "schedule", "key", {}, execute) == {"ok": True}


def test_missing_key_rejected(db):
    with pytest.raises(HTTPException) as error:
        execute_operation(db, 1, "schedule", None, {}, lambda: pytest.fail())
    assert error.value.status_code == 400


def test_route_enqueues_once_without_running_schedule(db, monkeypatch):
    from backend.app import main as api
    from backend.app.services import schedule_queue_service as queue
    from backend.app.models.User import User
    import json
    from backend.test.test_schedule_lock import FakeRedis
    monkeypatch.setattr(queue, "redis_client", FakeRedis())
    monkeypatch.setattr(api, "get_session_credentials", lambda request: None)
    schedule = Mock(return_value={"scheduled": []})
    create = Mock(return_value=[])
    monkeypatch.setattr(api, "schedule", schedule)
    monkeypatch.setattr(api, "create_events_for_schedule", create)
    db.add(User(id=7, name="Test", email="test@example.test", google_sub="test"))
    db.commit()
    request = SimpleNamespace(headers={"Idempotency-Key": "route-test"}, cookies={"session_id": "test-session"})
    payload = api.ScheduleRequest(tasks=[])
    first = api.schedule_tasks_api(request, payload, SimpleNamespace(id=7), db)
    second = api.schedule_tasks_api(request, payload, SimpleNamespace(id=7), db)
    assert first.status_code == second.status_code == 202
    assert json.loads(first.body)["job_id"] == json.loads(second.body)["job_id"]
    assert db.query(ScheduleOperation).count() == 1
    schedule.assert_not_called()
    create.assert_not_called()


def test_status_query_is_scoped_to_current_user(db):
    from backend.app import main as api
    execute_operation(db, 1, "schedule_tasks_api", "key", {}, lambda: {"ok": True})
    assert api.get_schedule_operation("key", "schedule_tasks_api", SimpleNamespace(id=1), db)["status"] == "COMPLETED"
    with pytest.raises(HTTPException) as error:
        api.get_schedule_operation("key", "schedule_tasks_api", SimpleNamespace(id=2), db)
    assert error.value.status_code == 404


