"""Isolated HTTP/PostgreSQL benchmark. See README.md; never uses DATABASE_URL."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from datetime import datetime, timedelta
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
from unittest.mock import patch
from uuid import uuid4

import requests
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

METRICS = ContextVar("benchmark_metrics", default=None)
ROOT = Path(__file__).resolve().parents[1]


def engine_for(url, schema):
    parsed = make_url(url)
    if parsed.get_backend_name() != "postgresql" or parsed.host not in ("localhost", "127.0.0.1") or parsed.database != "smartscheduler_test":
        raise ValueError("Use only local PostgreSQL database smartscheduler_test")
    if not schema.startswith("bench_") or not schema[6:].isalnum():
        raise ValueError("Invalid isolated schema")
    return create_engine(url, pool_pre_ping=True, connect_args={"options": f"-csearch_path={schema}"})


class FakeRequest:
    def __init__(self, result):
        self.result = result

    def execute(self):
        return self.result


class FakeBatch:
    def __init__(self):
        self.entries = []

    def add(self, request, callback, request_id):
        self.entries.append((request, callback, request_id))

    def execute(self):
        for request, callback, request_id in self.entries:
            callback(request_id, request.execute(), None)


class FakeCalendar:
    def calendarList(self):
        return self

    def events(self):
        return self

    def list(self, **kwargs):
        if "calendarId" not in kwargs:
            return FakeRequest({"items": [{"id": "primary", "selected": True}]})
        start = datetime(2030, 1, 7, 12)
        return FakeRequest({"items": [
            {"start": {"dateTime": (start + timedelta(days=i)).isoformat()},
             "end": {"dateTime": (start + timedelta(days=i, hours=1)).isoformat()}}
            for i in range(7)
        ]})

    def insert(self, calendarId, body):
        return FakeRequest({"id": uuid4().hex, **body})

    def delete(self, **kwargs):
        return FakeRequest({})

    def new_batch_http_request(self):
        return FakeBatch()


class FixedDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2030, 1, 7, 8)


def serve(url, schema, port):
    import uvicorn
    from backend.app import main as api
    from backend.app.services import google_events_service as calendar, scheduler_service
    engine = engine_for(url, schema)
    sessions = sessionmaker(bind=engine, autoflush=False)

    @event.listens_for(engine, "before_cursor_execute")
    def before(conn, cursor, statement, parameters, context, executemany):
        context.benchmark_start = time.perf_counter()

    @event.listens_for(engine, "after_cursor_execute")
    def after(conn, cursor, statement, parameters, context, executemany):
        metrics = METRICS.get()
        if metrics is not None:
            metrics["sql_ms"] += (time.perf_counter() - context.benchmark_start) * 1000
            metrics["sql_calls"] += 1

    def get_db():
        with sessions() as db:
            yield db

    def get_session(token):
        if token.startswith("bench-") and token[6:].isdigit() and 1 <= int(token[6:]) <= 100:
            return {"user_id": int(token[6:]), "credentials": {"token": "fake"}}
        return None

    def timed(function, key):
        def wrapper(*args, **kwargs):
            started = time.perf_counter()
            try:
                return function(*args, **kwargs)
            finally:
                metrics = METRICS.get()
                if metrics is not None:
                    metrics[key] = (time.perf_counter() - started) * 1000
        return wrapper

    @api.app.middleware("http")
    async def timing(request, call_next):
        metrics = {"sql_ms": 0, "sql_calls": 0}
        token = METRICS.set(metrics)
        try:
            response = await call_next(request)
            for name, value in metrics.items():
                response.headers[f"X-Bench-{name}"] = str(value)
            return response
        finally:
            METRICS.reset(token)

    api.app.dependency_overrides[api.get_db] = get_db
    with patch.object(api, "get_session", get_session), patch.object(calendar, "get_calendar_service", lambda creds: FakeCalendar()), patch.object(scheduler_service, "datetime", FixedDatetime), patch.object(api, "schedule", timed(api.schedule, "schedule_ms")), patch.object(api, "create_events_for_schedule", timed(api.create_events_for_schedule, "persistence_ms")):
        uvicorn.run(api.app, host="127.0.0.1", port=port, access_log=False, log_level="warning")


def percentile(values, p):
    return sorted(values)[max(0, math.ceil(len(values) * p) - 1)] if values else None


def run(args):
    from backend.app.database.base import Base
    from backend.app.models.User import User
    from backend.app.models.Task import Task
    from backend.app.models.Scheduled_Blocks import Scheduled_Blocks
    from backend.app.models.Action_Log import ActionLog
    schema = "bench_" + uuid4().hex
    engine = engine_for(args.url, schema)
    process = None
    rows = []
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with engine.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            Base.metadata.create_all(conn)
            conn.execute(User.__table__.insert(), [
                {"id": i, "name": f"User {i}", "email": f"u{i}@example.test", "google_sub": f"bench-{i}"}
                for i in range(1, 101)
            ])
        env = os.environ.copy()
        env["SMARTSCHEDULER_TEST_DATABASE_URL"] = args.url
        with output.with_suffix(".server.log").open("w") as log:
            process = subprocess.Popen([sys.executable, "-m", "backend.test.benchmark_workflow", "--serve", "--schema", schema, "--port", str(args.port)], env=env, stdout=log, stderr=log)
            base = f"http://127.0.0.1:{args.port}"
            for _ in range(100):
                if process.poll() is not None:
                    raise RuntimeError("Benchmark server failed; see server log")
                try:
                    if requests.get(base + "/", timeout=1).status_code == 200:
                        break
                except requests.RequestException:
                    pass
                time.sleep(0.2)
            else:
                raise RuntimeError("Benchmark server startup timed out")

            payload = {"tasks": [
                {"title": f"Task {i}", "deadline": "2030-01-14", "estimated_duration": 0.5,
                 "depends_on": [f"Task {i-1}"] if i else []}
                for i in range(args.tasks)
            ]}
            for repeat in range(args.repeats):
                for concurrency in args.concurrency:
                    # Same starting dataset at every level; only this run's unique schema.
                    with engine.begin() as conn:
                        conn.execute(text("TRUNCATE action_logs, schedule_blocks, tasks RESTART IDENTITY"))
                    for _ in range(5):
                        response = requests.post(base + "/scheduledtasks", json=payload, cookies={"session_id": "bench-100"}, timeout=30)
                        response.raise_for_status()
                    started = time.perf_counter()
                    deadline = started + args.seconds

                    def worker(user):
                        samples = []
                        with requests.Session() as client:
                            client.cookies.set("session_id", f"bench-{user}")
                            while time.perf_counter() < deadline:
                                begin = time.perf_counter()
                                sample = {"ok": False}
                                try:
                                    response = client.post(base + "/scheduledtasks", json=payload, timeout=30)
                                    sample["ms"] = (time.perf_counter() - begin) * 1000
                                    sample["status"] = response.status_code
                                    body = response.json()
                                    scheduled = body.get("schedule", {}).get("scheduled", [])
                                    created = body.get("created_events", [])
                                    sample["ok"] = response.status_code == 200 and len(scheduled) == args.tasks and not body["schedule"]["unscheduled"] and len(created) == args.tasks
                                    if sample["ok"]:
                                        for i, item in enumerate(scheduled):
                                            left, right = datetime.fromisoformat(item["start"]), datetime.fromisoformat(item["end"])
                                            assert item["title"] == f"Task {i}"
                                            assert right - left == timedelta(minutes=30)
                                            if i:
                                                assert left >= datetime.fromisoformat(scheduled[i-1]["end"])
                                    for key in ("schedule_ms", "persistence_ms", "sql_ms", "sql_calls"):
                                        sample[key] = float(response.headers.get(f"X-Bench-{key}", 0))
                                except Exception as exc:
                                    sample["ok"] = False
                                    sample["error"] = type(exc).__name__
                                sample.setdefault("ms", (time.perf_counter() - begin) * 1000)
                                samples.append(sample)
                        return samples

                    with ThreadPoolExecutor(max_workers=concurrency) as pool:
                        groups = list(pool.map(worker, range(1, concurrency + 1)))
                    elapsed = time.perf_counter() - started
                    samples = [sample for group in groups for sample in group]
                    success = sum(s["ok"] for s in samples)
                    with engine.connect() as conn:
                        tasks_count = conn.scalar(text("SELECT count(*) FROM tasks"))
                        blocks_count = conn.scalar(text("SELECT count(*) FROM schedule_blocks"))
                        mismatches = conn.scalar(text("SELECT count(*) FROM schedule_blocks b JOIN tasks t ON t.id=b.task_id WHERE b.user_id <> t.user_id"))
                    expected = (success + 5) * args.tasks
                    row = {"repeat": repeat + 1, "concurrency": concurrency, "requests": len(samples), "seconds": elapsed,
                           "rps": len(samples) / elapsed, "error_rate": 1 - success / len(samples),
                           "p50_ms": percentile([s["ms"] for s in samples], .5), "p95_ms": percentile([s["ms"] for s in samples], .95),
                           "stage_p50_ms": {key: percentile([s[key] for s in samples if key in s], .5) for key in ("schedule_ms", "persistence_ms", "sql_ms", "sql_calls")},
                           "database_counts_correct": tasks_count == blocks_count == expected and mismatches == 0,
                           "task_rows": tasks_count, "block_rows": blocks_count, "expected_rows": expected,
                           "ownership_mismatches": mismatches, "samples": samples}
                    rows.append(row)
                    print(json.dumps({key: value for key, value in row.items() if key != "samples"}), flush=True)
                    assert row["database_counts_correct"], "Persisted row counts or ownership mismatch"
    finally:
        if process is not None:
            process.terminate()
            process.wait(timeout=15)
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        engine.dispose()
        source = ROOT / "app/services/google_events_service.py"
        output.write_text(json.dumps({"python": platform.python_version(), "platform": platform.platform(),
            "service_sha256": hashlib.sha256(source.read_bytes()).hexdigest(), "tasks_per_request": args.tasks,
            "scope": "Local HTTP, one Uvicorn worker, real PostgreSQL, default SQLAlchemy pool, fake zero-latency Calendar and session lookup; closed-loop no think time; same host generator",
            "results": rows}, indent=2), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--schema")
    parser.add_argument("--port", type=int, default=8097)
    parser.add_argument("--url", default=os.getenv("SMARTSCHEDULER_TEST_DATABASE_URL"))
    parser.add_argument("--seconds", type=int, default=10)
    parser.add_argument("--tasks", type=int, default=10)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--concurrency", nargs="+", type=int, default=[1, 10, 25])
    parser.add_argument("--output", default="backend/test/results/workflow_baseline.json")
    args = parser.parse_args()
    if not args.url:
        parser.error("Set SMARTSCHEDULER_TEST_DATABASE_URL to the local test database")
    if args.serve:
        serve(args.url, args.schema, args.port)
    else:
        run(args)
