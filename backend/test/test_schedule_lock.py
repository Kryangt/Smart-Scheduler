from backend.app.services import idempotency_service as idempotency
"""Core Redis lock tests with no external services."""
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from backend.app.services import schedule_lock_service as locks


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.mutex = threading.Lock()
        self.queue = []

    def set(self, key, value, nx, ex):
        assert nx and ex == locks.LOCK_TTL_SECONDS
        with self.mutex:
            if key in self.values:
                return None
            self.values[key] = value
            return True

    def get(self, key):
        return self.values.get(key)

    def rpush(self, key, value):
        self.queue.append((key, value))

    def blpop(self, key, timeout):
        return self.queue.pop(0) if self.queue else None

    def eval(self, script, count, key, token, *args):
        with self.mutex:
            if self.values.get(key) != token:
                return 0
            if script == locks.RENEW_SCRIPT:
                return 1
            del self.values[key]
            return 1


@pytest.fixture
def redis_client(monkeypatch):
    client = FakeRedis()
    monkeypatch.setattr(locks, 'redis_client', client)
    monkeypatch.setattr(idempotency, "execute_operation", lambda db, user, operation, key, payload, execute, **kwargs: execute())
    return client


def test_same_user_conflicts_other_user_can_enter(redis_client):
    with locks.user_schedule_lock(7):
        with ThreadPoolExecutor(max_workers=1) as pool:
            def attempt():
                with pytest.raises(HTTPException) as error:
                    with locks.user_schedule_lock(7):
                        pytest.fail('Busy lock entered')
                assert error.value.status_code == 409
                with locks.user_schedule_lock(8):
                    pass
            pool.submit(attempt).result(timeout=3)
    assert not redis_client.values


def test_exception_releases_lock(redis_client):
    with pytest.raises(ValueError):
        with locks.user_schedule_lock(7):
            raise ValueError('business failure')
    assert not redis_client.values
    with locks.user_schedule_lock(7):
        pass


def test_old_owner_cannot_delete_replacement(redis_client):
    key = 'schedule:lock:user:7'
    with locks.user_schedule_lock(7):
        # Model expiry followed by a new owner acquiring the same key.
        redis_client.values[key] = 'new-owner'
    assert redis_client.values[key] == 'new-owner'


def test_lease_detects_replacement(redis_client):
    with locks.user_schedule_lock(7) as lease:
        lease.check()
        redis_client.values[lease.key] = "replacement"
        with pytest.raises(locks.LockLost):
            lease.check()


def test_renewal_checks_owner_and_stops_after_takeover(redis_client, monkeypatch):
    renewed = threading.Event()
    original_eval = redis_client.eval

    def record(script, *args):
        result = original_eval(script, *args)
        if script == locks.RENEW_SCRIPT and result:
            renewed.set()
        return result

    monkeypatch.setattr(redis_client, "eval", record)
    monkeypatch.setattr(locks, "RENEW_INTERVAL_SECONDS", 0.01)
    with locks.user_schedule_lock(7) as lease:
        assert renewed.wait(2)
        redis_client.values[lease.key] = "replacement"
        assert lease.lost.wait(2)
        with pytest.raises(locks.LockLost):
            lease.check()
    assert redis_client.values[lease.key] == "replacement"


@pytest.mark.parametrize('route', ['events', 'scheduledtasks', 'task-confirmation'])
def test_routes_enqueue_even_while_worker_holds_lock(redis_client, monkeypatch, route):
    from backend.app import main as api
    from backend.app.services import schedule_queue_service as queue
    enqueue = Mock(return_value=SimpleNamespace(status="QUEUED"))
    monkeypatch.setattr(queue, "enqueue_calendar_sync_task", enqueue)
    monkeypatch.setattr(queue, "get_sync_job_status", lambda *args: {"job_id": 1, "status": "QUEUED"})
    monkeypatch.setattr(api, 'get_session_credentials', lambda request: None)
    schedule = Mock()
    create = Mock()
    confirm = Mock()
    monkeypatch.setattr(api, 'schedule', schedule)
    monkeypatch.setattr(api, 'create_events_batch', create)
    monkeypatch.setattr(api, 'handle_task_confirmation', confirm)
    user = SimpleNamespace(id=7)
    calls = {
        'events': lambda: api.create_event_api(SimpleNamespace(headers={}, cookies={}), api.CreateEventRequest(date='2030-01-01', start='09:00', end='10:00'), user, None),
        'scheduledtasks': lambda: api.schedule_tasks_api(SimpleNamespace(headers={}, cookies={}), api.ScheduleRequest(tasks=[]), user, None),
        'task-confirmation': lambda: api.confirm_tasks_api(SimpleNamespace(headers={}, cookies={}), api.TaskConfirmationRequest(decision='yes', structured_tasks=[]), user, None),
    }
    with locks.user_schedule_lock(7):
        assert calls[route]().status_code == 202
    enqueue.assert_called_once()
    schedule.assert_not_called()
    create.assert_not_called()
    confirm.assert_not_called()


def test_negative_confirmation_does_not_take_lock(redis_client, monkeypatch):
    from backend.app import main as api
    monkeypatch.setattr(api, 'get_session_credentials', lambda request: None)
    monkeypatch.setattr(api, 'handle_task_confirmation', lambda **kwargs: {'status': 'feedback'})
    with locks.user_schedule_lock(7):
        result = api.confirm_tasks_api(SimpleNamespace(headers={}), api.TaskConfirmationRequest(decision='no', structured_tasks=[]), SimpleNamespace(id=7), None)
    assert result == {'status': 'feedback'}


