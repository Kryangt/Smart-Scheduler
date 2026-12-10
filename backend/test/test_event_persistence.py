"""Regression coverage for task/block relationships in batched persistence."""
import pytest
from sqlalchemy import select

from backend.app.models.Task import Task
from backend.app.models.Scheduled_Blocks import Scheduled_Blocks
from backend.app.models.User import User
from backend.app.services import google_events_service as calendar
from backend.test.test_api_database_isolation import database  # shared isolated DB fixture
from backend.test.google_events_service_test import FakeCalendarService


@pytest.mark.parametrize("count", [1, 10])
def test_batch_persists_each_block_with_its_own_task(database, monkeypatch, count):
    monkeypatch.setattr(calendar, "get_calendar_service", lambda creds: FakeCalendarService())
    specs = [
        {"date": "2030-01-07", "start": f"{8 + i:02}:00", "end": f"{9 + i:02}:00",
         "summary": f"Batch task {i}", "estimated_duration": 60}
        for i in range(count)
    ]
    created = calendar.create_events_batch(None, database.get(User, 101), database, "primary", specs)
    database.expire_all()
    pairs = database.execute(
        select(Task, Scheduled_Blocks).join(Scheduled_Blocks, Scheduled_Blocks.task_id == Task.id)
        .where(Task.title.like("Batch task %"))
    ).all()
    assert len(created) == len(pairs) == count
    assert {task.title for task, block in pairs} == {spec["summary"] for spec in specs}
    assert len({block.task_id for task, block in pairs}) == count
    for task, block in pairs:
        assert task.user_id == block.user_id == 101
        assert task.earlist_start_time == block.start_time
        assert task.deadline == block.end_time
        assert task.estimated_duration == 60
