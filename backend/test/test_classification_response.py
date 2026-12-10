import pytest
from backend.app.models.Task import Task
from backend.app import main as api
from backend.app.models.User import User
from backend.app.services import google_events_service as calendar
from backend.test.test_api_database_isolation import database
from backend.test.google_events_service_test import FakeCalendarService


@pytest.mark.parametrize("prediction", [
    {"status": "classified", "domain": "work", "effort": "mental", "model_version": "test-v1",
     "domain_confidence": 0.9, "effort_confidence": 0.8},
    {"status": "unavailable", "reason": "timeout"},
    {"status": "uncertain", "domain": "personal", "effort": "mixed", "model_version": "test-v1",
     "domain_confidence": 0.5, "effort_confidence": 0.5},
])
def test_predictions_are_response_only(database, monkeypatch, prediction):
    monkeypatch.setattr(api, "classify_titles", lambda titles: [prediction for _ in titles])
    monkeypatch.setattr(calendar, "get_calendar_service", lambda creds: FakeCalendarService())
    schedule = {"scheduled": [{"title": "Write report", "start": "2030-01-07T09:00:00",
                               "end": "2030-01-07T10:00:00", "estimated_duration": 60}]}
    api.create_events_for_schedule(None, database.get(User, 101), database, "primary", schedule)
    assert schedule["scheduled"][0]["classification"] == prediction
    assert schedule["scheduled"][0]["google_event_id"] == "event-0"
    database.expire_all()
    records = api._events_retrive(101, database)["events"]
    saved = next(record for record in records if record["summary"] == "Write report")
    assert "classification" not in saved
    assert "google_event_id" not in saved
    assert "classification" not in Task.__table__.columns
    assert "google_event_id" not in Task.__table__.columns
    assert all(record["summary"] != "Write report" for record in api._events_retrive(202, database)["events"])
