"""Real SQL tests; temporary SQLite by default, explicit test PostgreSQL optional."""

import os
from datetime import datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from backend.app import main as api
from backend.app.database.base import Base
from backend.app.models.Task import Task
from backend.app.models.User import User


@pytest.fixture
def database(tmp_path):
    # Never use the application's DATABASE_URL or initialize its engine.
    test_url = os.environ.get("SMARTSCHEDULER_TEST_DATABASE_URL")
    if test_url:
        if make_url(test_url).get_backend_name() != "postgresql":
            raise ValueError("SMARTSCHEDULER_TEST_DATABASE_URL must be PostgreSQL")
        engine = create_engine(test_url)
    else:
        engine = create_engine(
            "sqlite:///" + (tmp_path / "isolation.sqlite").as_posix(),
            connect_args={"check_same_thread": False},
        )

    try:
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                if test_url:
                    # All DDL and rows live in a unique schema and are rolled back.
                    schema = "scheduler_test_" + uuid4().hex
                    connection.execute(text(f'CREATE SCHEMA "{schema}"'))
                    connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
                Base.metadata.create_all(connection)
                with Session(bind=connection) as db:
                    db.add_all([
                        User(id=101, name="Alice", email="alice@example.test", google_sub="test-alice"),
                        User(id=202, name="Bob", email="bob@example.test", google_sub="test-bob"),
                    ])
                    db.flush()
                    db.add_all([
                        Task(id=11, user_id=101, title="Alice private task", priority=1,
                             earlist_start_time=datetime(2030, 1, 7, 9),
                             deadline=datetime(2030, 1, 7, 10)),
                        Task(id=22, user_id=202, title="Bob private task", priority=1,
                             earlist_start_time=datetime(2030, 1, 7, 11),
                             deadline=datetime(2030, 1, 7, 12)),
                    ])
                    db.flush()
                    yield db
            finally:
                if transaction.is_active:
                    transaction.rollback()
    finally:
        engine.dispose()


@pytest.fixture
def client(database, monkeypatch):
    sessions = {
        "alice-session": {"user_id": 101},
        "bob-session": {"user_id": 202},
        "deleted-user-session": {"user_id": 999},
        "unlinked-session": {"credentials": {}},
    }
    monkeypatch.setattr(api, "get_session", sessions.get)
    # Keep get_current_user intact: these tests exercise authentication itself.
    previous_overrides = api.app.dependency_overrides.copy()
    api.app.dependency_overrides.clear()
    api.app.dependency_overrides[api.get_db] = lambda: database
    try:
        with TestClient(api.app) as test_client:
            yield test_client
    finally:
        api.app.dependency_overrides.clear()
        api.app.dependency_overrides.update(previous_overrides)


@pytest.mark.parametrize("cookie,detail", [
    (None, "User not authenticated"),
    ("invalid-session", "Session expired or invalid"),
    ("expired-session", "Session expired or invalid"),
    ("deleted-user-session", "User not found"),
    ("unlinked-session", "No user is associated with this session"),
])
def test_initial_rejects_unauthenticated_requests(client, cookie, detail):
    if cookie is not None:
        client.cookies.set("session_id", cookie)

    response = client.get("/initial")

    assert response.status_code == 401
    assert response.json() == {"detail": detail}


@pytest.mark.parametrize("cookie,event_id,title", [
    ("alice-session", "database-task-11", "Alice private task"),
    ("bob-session", "database-task-22", "Bob private task"),
])
def test_initial_returns_only_authenticated_users_tasks(client, cookie, event_id, title):
    client.cookies.set("session_id", cookie)

    # A supplied user_id must not override the authenticated identity.
    response = client.get("/initial", params={"user_id": 202 if cookie == "alice-session" else 101})

    assert response.status_code == 200
    events = response.json()["events"]
    assert [(event["id"], event["summary"]) for event in events] == [(event_id, title)]
