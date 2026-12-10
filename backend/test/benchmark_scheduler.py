"""Run: python -m backend.test.benchmark_scheduler (no external services)."""

import hashlib
import json
import math
import os
import platform
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from backend.app.services import scheduler_service as scheduler


NOW = datetime(2030, 1, 7, 8)
DEADLINE = (NOW + timedelta(days=60)).date().isoformat()
REPETITIONS = 100
WARMUPS = 5


class FixedDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2030, 1, 7, 8)


def workload(count, scenario):
    tasks = [
        {
            "title": f"Task {i}", "deadline": DEADLINE,
            "estimated_duration": 0.5,
            "depends_on": [f"Task {i - 1}"] if scenario == "dependency_chain" and i else [],
        }
        for i in range(count)
    ]
    busy = []
    if scenario != "empty_calendar":
        for day in range(91):
            for hour in (10, 14):
                start = NOW.replace(hour=hour) + timedelta(days=day)
                busy.append((start, start + timedelta(hours=1)))
    events = [
        {"start": {"dateTime": start.isoformat()}, "end": {"dateTime": end.isoformat()}}
        for start, end in busy
    ]
    return tasks, events, busy


def validate(result, tasks, busy):
    assert not result["unscheduled"]
    assert len(result["scheduled"]) == len(tasks)
    by_title = {item["title"]: item for item in result["scheduled"]}
    assert set(by_title) == {task["title"] for task in tasks}
    intervals = []
    for task in tasks:
        item = by_title[task["title"]]
        start, end = (datetime.fromisoformat(item[key]) for key in ("start", "end"))
        assert start >= NOW
        assert end - start == timedelta(minutes=30)
        assert item["estimated_duration"] == 30
        assert start.date() == end.date() and start.hour >= 8
        assert end <= end.replace(hour=22, minute=0, second=0)
        assert all(end <= left or start >= right for left, right in busy)
        for dependency in task["depends_on"]:
            assert datetime.fromisoformat(by_title[dependency]["end"]) <= start
        intervals.append((start, end))
    intervals.sort()
    assert all(left[1] <= right[0] for left, right in zip(intervals, intervals[1:]))
    assert result["deadline_misses"] == 0


def main():
    rows = []
    for scenario in ("empty_calendar", "busy_calendar", "dependency_chain"):
        for count in (10, 100, 1000):
            tasks, events, busy = workload(count, scenario)
            elapsed = []
            with patch.object(scheduler, "datetime", FixedDatetime), patch.object(
                scheduler, "get_events", lambda creds, end_time=None: {"events": events}
            ):
                for index in range(WARMUPS + REPETITIONS):
                    started = perf_counter()
                    result = scheduler.schedule(None, tasks)
                    duration_ms = (perf_counter() - started) * 1000
                    # Validation is deliberately outside the measured interval.
                    validate(result, tasks, busy)
                    if index >= WARMUPS:
                        elapsed.append(duration_ms)
            ordered = sorted(elapsed)
            row = {
                "scenario": scenario, "tasks": count, "calendar_events": len(events),
                "repetitions": REPETITIONS, "p50_ms": statistics.median(elapsed),
                "p95_ms": ordered[math.ceil(0.95 * len(ordered)) - 1],
                "min_ms": min(elapsed), "max_ms": max(elapsed),
                "scheduled": len(result["scheduled"]), "correctness_checks": "passed",
                "samples_ms": elapsed,
            }
            rows.append(row)
            print(f'{scenario:18} tasks={count:4} p50={row["p50_ms"]:8.2f}ms '
                  f'p95={row["p95_ms"]:8.2f}ms checks=passed', flush=True)
    output = Path(__file__).parent / "results" / "scheduler_performance.json"
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps({
        "measured_at_utc": datetime.now(timezone.utc).isoformat(),
        "python": platform.python_version(), "platform": platform.platform(),
        "processor": platform.processor(), "logical_cpus": os.cpu_count(),
        "scheduler_sha256": hashlib.sha256(Path(scheduler.__file__).read_bytes()).hexdigest(),
        "warmups_per_case": WARMUPS, "frozen_now": NOW.isoformat(),
        "deadline": DEADLINE,
        "scope": "Sequential local scheduler calls; real interval calculation; mocked Calendar; no HTTP, DB, Redis, or LLM",
        "results": rows,
    }, indent=2), encoding="utf-8")
    print(f"Saved raw samples and environment details to {output}")


if __name__ == "__main__":
    main()
