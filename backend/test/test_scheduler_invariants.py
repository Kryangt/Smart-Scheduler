"""Local scheduler tests: no database, Google account, or LLM required."""

from datetime import datetime, timedelta

import pytest

from backend.app.services import scheduler_service as scheduler


@pytest.fixture(autouse=True)
def fixed_clock_and_calendar(monkeypatch):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            value = cls(2030, 1, 7, 8)
            return value if tz is None else value.astimezone(tz)

    monkeypatch.setattr(scheduler, "datetime", FixedDatetime)
    monkeypatch.setattr(
        scheduler, "get_events", lambda creds, end_time=None: {"events": []}
    )


def task(title, hours=1, **overrides):
    return {
        "title": title,
        "deadline": "2030-01-07",
        "estimated_duration": hours,
        **overrides,
    }


def test_scheduled_tasks_do_not_overlap_and_preserve_duration():
    result = scheduler.schedule(None, [task("Research"), task("Draft"), task("Review")])

    assert result["unscheduled"] == []
    assert {item["title"] for item in result["scheduled"]} == {"Research", "Draft", "Review"}
    intervals = sorted(
        (datetime.fromisoformat(item["start"]), datetime.fromisoformat(item["end"]))
        for item in result["scheduled"]
    )
    for start, end in intervals:
        assert end - start == timedelta(hours=1)
        assert datetime(2030, 1, 7, 8) <= start < end <= datetime(2030, 1, 7, 22)
    for previous, current in zip(intervals, intervals[1:]):
        assert previous[1] <= current[0]


def test_overlapping_calendar_events_are_respected(monkeypatch):
    monkeypatch.setattr(scheduler, "get_events", lambda creds, end_time=None: {
        "events": [
            {"start": {"dateTime": "2030-01-07T08:00:00"},
             "end": {"dateTime": "2030-01-07T09:30:00"}},
            {"start": {"dateTime": "2030-01-07T09:00:00"},
             "end": {"dateTime": "2030-01-07T10:00:00"}},
        ]
    })

    result = scheduler.schedule(None, [task("Work")])

    assert result["unscheduled"] == []
    assert len(result["scheduled"]) == 1
    assert result["scheduled"][0]["start"] == "2030-01-07T10:00:00"
    assert result["scheduled"][0]["end"] == "2030-01-07T11:00:00"


def test_separate_short_slots_cannot_fit_one_continuous_task(monkeypatch):
    monkeypatch.setattr(scheduler, "find_free_intervals", lambda creds, end: [
        (datetime(2030, 1, 7, 9), datetime(2030, 1, 7, 9, 30)),
        (datetime(2030, 1, 7, 10), datetime(2030, 1, 7, 10, 30)),
    ])

    result = scheduler.schedule(None, [task("One hour")])

    assert result["scheduled"] == []
    assert len(result["unscheduled"]) == 1
    assert result["unscheduled"][0]["reason"] == "no_available_interval"


def test_unscheduled_dependency_prevents_dependent_task(monkeypatch):
    monkeypatch.setattr(scheduler, "find_free_intervals", lambda creds, end: [
        (datetime(2030, 1, 7, 9), datetime(2030, 1, 7, 10)),
    ])

    result = scheduler.schedule(None, [
        task("Draft", depends_on=["Research"]),
        task("Research", hours=2),
    ])

    assert result["scheduled"] == []
    assert {item["title"]: item["reason"] for item in result["unscheduled"]} == {
        "Research": "no_available_interval",
        "Draft": "dependency_unscheduled",
    }


@pytest.mark.parametrize("hours", [0, -1])
def test_nonpositive_duration_is_rejected(hours):
    with pytest.raises(ValueError, match="estimated_duration must be greater than zero"):
        scheduler.schedule(None, [task("Invalid", hours=hours)])


def test_fractional_hours_are_converted_to_minutes():
    result = scheduler.schedule(None, [task("Ninety minutes", hours=1.5)])

    assert result["unscheduled"] == []
    assert len(result["scheduled"]) == 1
    item = result["scheduled"][0]
    assert item["estimated_duration"] == 90
    assert datetime.fromisoformat(item["end"]) - datetime.fromisoformat(item["start"]) == timedelta(minutes=90)


def test_empty_input_does_not_fetch_calendar(monkeypatch):
    def unexpected_calendar_call(*args, **kwargs):
        pytest.fail("Empty input should not fetch Google Calendar")

    monkeypatch.setattr(scheduler, "get_events", unexpected_calendar_call)

    assert scheduler.schedule(None, []) == {
        "scheduled": [], "unscheduled": [], "total_lateness": 0.0, "deadline_misses": 0,
    }
