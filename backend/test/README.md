# Local authentication and database tests

## Scheduling workflow HTTP benchmark

Start a disposable PostgreSQL instance (Docker must be running):

```powershell
docker run --detach --rm --name smartscheduler-workflow-bench --publish 127.0.0.1:55432:5432 --env POSTGRES_USER=scheduler_test --env POSTGRES_PASSWORD=local_test_only --env POSTGRES_DB=smartscheduler_test postgres:17
$env:SMARTSCHEDULER_TEST_DATABASE_URL = 'postgresql://scheduler_test:local_test_only@127.0.0.1:55432/smartscheduler_test'
python -m backend.test.benchmark_workflow
docker stop smartscheduler-workflow-bench
```

The harness only accepts a local database named `smartscheduler_test`. It creates
and later drops its own unique schema, seeds 100 users, and starts a separate
single-worker Uvicorn process on localhost:8097. Use `--port` if needed.
Each request creates ten half-hour tasks in a dependency chain against seven
fake Calendar events. The clock is fixed. Only the Calendar client and session
lookup are replaced: authentication/user lookup, request validation, scheduling,
event preparation, SQLAlchemy writes and PostgreSQL commits are real.

Defaults: 1, 10, 25 concurrent clients; 10 seconds per level; three repeats;
five warmup requests per level. `--seconds`, `--concurrency`, `--tasks`,
`--repeats`, and `--output` customize runs. Each client sends another request
as soon as the previous one finishes (closed-loop, no think time). These are
short diagnostic trials, not sustained capacity tests. All runs start with
empty task/block tables; the tables grow as requests complete.

Raw results include HTTP latency, error rate, achieved RPS, scheduling time,
event preparation/persistence time, and SQL execution count/time. Stage times
overlap (SQL is included in persistence), and do not fully measure server queue
or pool waiting time. Correctness checks verify response counts, durations,
dependency ordering, committed row totals, and task/block ownership.

The fake Calendar responds immediately and does not retain previous writes.
This tests independent scheduling requests, not cross-request conflict handling
or Google reliability. Redis and OAuth latency are excluded. Load generator,
server and PostgreSQL share the local machine, so results do not establish
Cloud Run capacity. The benchmark records the persistence service source hash.
Logs and JSON are written under `backend/test/results`; choose different output
paths to preserve before/after runs.

See `results/workflow_report.md` for the measured baseline, optimization,
limitations, and an appropriately scoped resume statement. Use an output such
as `--output backend/test/results/workflow_rerun.json` to retain these results.

## Scheduler performance baseline

```powershell
python -m backend.test.benchmark_scheduler
```

Runs 10, 100, and 1,000 half-hour tasks against an empty calendar, a calendar
with 182 busy events, and that busy calendar with a chain of task dependencies.
Time is fixed, deadlines are 60 days ahead, and the scheduler's additional
30-day search horizon remains enabled. Each case gets five warmups followed
by 100 measured sequential calls. Calendar retrieval is mocked; interval
calculation and scheduling are real. Assertions after each call check task
counts, durations, collisions, work hours, dependencies, and missed deadlines.
Assertions are excluded from timings. Failures stop the benchmark.

Raw timings, p50/p95, environment information, and the scheduler source hash
are saved to `backend/test/results/scheduler_performance.json` (overwritten
on each run). These are local algorithm timings, not API latency, concurrent
user capacity, or production throughput. No database or external API is used.

## Authentication and database isolation

Run from the repository root:

```powershell
python -m pytest backend/test/test_api_database_isolation.py -q
```

Requires the backend dependencies plus `pytest` and `httpx` in your Python environment.

By default each test creates a fresh SQLite database in pytest's temporary
directory. It inserts Alice, Bob, and one scheduled task for each. The real
authentication code and SQL query run through FastAPI's TestClient. Only session
lookup is replaced with an in-memory mapping; no Redis, Google, or LLM calls
are needed. An expired session is simulated as a missing session lookup;
these tests do not verify Redis TTL expiration.

The cases cover missing, invalid, expired, unlinked, and deleted-user sessions,
plus isolation in both directions. The isolation tests also send another user's
ID as a query parameter and verify that it cannot change the authenticated user.

## Run the same tests against PostgreSQL

Provision a dedicated test database, then explicitly set its URL:

```powershell
$env:SMARTSCHEDULER_TEST_DATABASE_URL = "postgresql://test_user:test_password@localhost:55432/smartscheduler_test"
python -m pytest backend/test/test_api_database_isolation.py -q
Remove-Item Env:SMARTSCHEDULER_TEST_DATABASE_URL
```

Use test credentials only. The fixture never falls back to `DATABASE_URL`.
Each PostgreSQL case creates a randomly named schema inside a transaction,
sets the connection's search path to that schema, creates tables, and inserts
fixtures. Teardown rolls back the schema and data and closes the connection.
The test account therefore needs permission to create schemas. Failure to
connect fails the tests; it does not silently switch to SQLite.

SQLite runs verify the user filter with real SQL, but do not establish
PostgreSQL-specific behavior or production capacity. These tests are sequential
read requests, not concurrency or load tests.
