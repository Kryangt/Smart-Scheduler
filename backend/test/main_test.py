from backend.app.services import idempotency_service as idempotency
import pytest
from backend.test.test_schedule_lock import FakeRedis
from backend.app.services import schedule_lock_service as locks

from fastapi.testclient import TestClient
from google.oauth2.credentials import Credentials
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from backend.app.database.connection import get_db
from backend.app.main import _events_retrive, app, get_current_user

client = TestClient(app)


def fake_credentials():
    return Credentials(
        token="fake",
        refresh_token="fake",
        token_uri="https://oauth2.googleapis.com/token",
        client_id="fake",
        client_secret="fake",
        scopes=[]
    )


def test_database_events_are_serialized_for_the_frontend():
    task = SimpleNamespace(
        id=12,
        title="Prepare presentation",
        earlist_start_time=datetime(2026, 8, 15, 9, 0),
        deadline=datetime(2026, 8, 15, 10, 30),
        priority=1,
        status="scheduled",
        estimated_duration=90,
    )
    scalar_result = SimpleNamespace(all=lambda: [task])
    db = SimpleNamespace(scalars=lambda statement: scalar_result)

    result = _events_retrive(userId=7, db_session=db)

    assert result == {
        "events": [{
            "id": "database-task-12",
            "summary": "Prepare presentation",
            "start": {"dateTime": "2026-08-15T09:00:00"},
            "end": {"dateTime": "2026-08-15T10:30:00"},
            "priority": "medium",
            "source": "database",
            "status": "scheduled",
            "estimated_duration": 90,
        }]
    }


@patch("backend.app.main.get_session_credentials")
@patch("backend.app.main.get_events")
def test_get_events(mock_get_events, mock_get_session_credentials):
    mock_get_session_credentials.return_value = fake_credentials()
    mock_get_events.return_value = {
        "events": [{"title": "Test Event"}]
    }

    response = client.get("/events")

    assert response.status_code == 200
    assert "events" in response.json()
    assert response.json()["events"][0]["title"] == "Test Event"


@patch("backend.app.main.get_session_credentials")
@patch("backend.app.main.create_events_batch")
def test_create_event_uses_authenticated_user_and_database(mock_batch, mock_credentials, isolated_schedule_lock):
    fake_db = SimpleNamespace()
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=7)
    app.dependency_overrides[get_db] = lambda: fake_db
    mock_credentials.return_value = fake_credentials()
    mock_batch.return_value = [{"id": "event-1"}]

    try:
        response = client.post("/events", json={
            "calendar": "primary",
            "date": "2026-08-10",
            "start": "09:00",
            "end": "10:00",
        })
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 202
    assert response.json()["job_id"] == 1
    assert isolated_schedule_lock.call_args.args[0] is fake_db
    assert isolated_schedule_lock.call_args.args[1] == 7
    mock_batch.assert_not_called()


@patch("backend.app.main.get_session_credentials")
@patch("backend.app.main.create_events_for_schedule")
@patch("backend.app.main.handle_task_confirmation")
def test_confirmation_uses_camel_case_request_fields(mock_handle, mock_create_events, mock_credentials, isolated_schedule_lock):
    fake_db = SimpleNamespace()
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=7)
    app.dependency_overrides[get_db] = lambda: fake_db
    mock_credentials.return_value = fake_credentials()
    mock_handle.return_value = {
        "status": "scheduled",
        "schedule": {"scheduled": [], "unscheduled": []},
    }
    mock_create_events.return_value = []

    try:
        response = client.post("/task-confirmation", json={
            "decision": "yes",
            "structured_tasks": [{
                "title": "Research",
                "deadline": "2026-08-10",
                "estimated_duration_minutes": 60,
                "reason": "Prepare",
                "depends_on": [],
            }],
            "clarifyMessages": [{"id": 1, "role": "user", "content": "Plan it"}],
            "feedbackMessages": [],
        })
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 202
    payload = isolated_schedule_lock.call_args.args[4]
    assert payload["clarifyMessages"][0]["content"] == "Plan it"
    assert payload["feedbackMessages"] == []
    mock_handle.assert_not_called()


@pytest.fixture(autouse=True)
def isolated_schedule_lock(monkeypatch):
    from unittest.mock import Mock
    from backend.app.services import schedule_queue_service as queue
    client = FakeRedis()
    monkeypatch.setattr(locks, "redis_client", client)
    enqueue = Mock(return_value=SimpleNamespace(status="QUEUED"))
    monkeypatch.setattr(queue, "enqueue_calendar_sync_task", enqueue)
    monkeypatch.setattr(queue, "get_sync_job_status", lambda *args: {"job_id": 1, "status": "QUEUED"})
    return enqueue
