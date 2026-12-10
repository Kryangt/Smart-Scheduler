# SmartScheule (temporary name)
SmartSchedule is a web application used to help students, workers, and managers schedule their time more wisely.
Inspired from my personal experience (always feel overwhelmed when a lot of tasks and dont know where to start).
The scheduler is synchronized with google calendar, so users can create tasks, and the scheduler can find the optimal time slot for those tasks before deadline (or minimum late days)

## Techniques used
- **Frontend**: HTML, CSS, Javascript, React
- **Backend**: Python, Fast API
- **Database**: SQLite (for now)
- **APIS**: Google Events API, Google Tasks API

## Features
- About to create event, view event, create task, and view tasks as normal scheduler
- Autonamically schedule a list of tasks into calendar aiming for minimize lateness
- AI-assisted to break down task into small tasks based on the provided task document
- Dynamically adjust existing tasks when adding new tasks and referenced to users' preference (e.g. routine of users, when the user is most productive)

## How to use
- The web application is still under development and does not support public use yet

## Backend setup

Install dependencies and initialize the database explicitly before starting the API:

```powershell
python -m pip install -r backend/requirements.txt
python -m backend.app.database.init_db
uvicorn backend.app.main:app --host 0.0.0.0 --port 8080
```

For Neon, set `MIGRATION_DATABASE_URL` to the direct (non-`-pooler`) connection
string before running `init_db`. Continue using the pooled `DATABASE_URL` for
normal application requests.

Set `OUTBOUND_HTTP_PROXY` only in environments that require an outbound proxy. The
application no longer assumes a proxy is running on localhost.

## Background scheduling

Scheduling POSTs (`/scheduledtasks`, `/events`, and positive `/task-confirmation`)
now save the request and return **202 + job_id**. The existing operation table is
the durable job record; no separate SyncJob table or queue package is required.

For an existing database, stop old API/workers, apply the additive migration,
then start the API and a separate worker process from the repository root:

```powershell
python -m backend.app.database.add_schedule_queue_fields
uvicorn backend.app.main:app --host 0.0.0.0 --port 8080
# A second terminal / separately managed worker service:
python -m backend.app.schedule_worker
```

Both processes need the same PostgreSQL and Redis configuration. Workers require
continuous execution (not a web instance that is suspended between HTTP requests).
Run multiple workers for parallel work across users. A Redis list carries user
IDs, not credentials or entire tasks. Every worker always selects that user's
earliest unfinished operation. Its database ID is the ordering number (increasing,
not necessarily consecutive per user); enqueue transactions serialize on the user
row so later submissions cannot commit first.

States: `QUEUED -> PREPARING -> PENDING_SYNC -> COMPLETED`. Transient network,
429/5xx and Google rate-limit 403 errors get up to three automatic retries with
exponential backoff and jitter. The retry timestamp is durable and the worker
scans pending heads every two seconds, including notifications lost after commit
or after dequeue. `FAILED` / `PARTIAL_FAILED` pause that user's later operations;
they never silently skip ahead. There is no automatic deletion/compensation of
successfully created calendar events.

`GET /api/jobs/{job_id}` returns status, counts, error, blocking job ID and final
result. `POST /api/jobs/{job_id}/retry` explicitly resumes a paused operation after
its cause is fixed. Both are authenticated and scoped to the current user. Existing
`GET /schedule-operations/{key}?operation_type=schedule_tasks_api` also works.
The frontend keeps the original key/payload, polls after 202, and shows completion
only when the worker finishes. Its current UI retains one unresolved submission
per account; the backend can queue multiple submissions from different clients.

The worker references the original Redis login session. If it expires, log in
again and retry; OAuth secrets are not stored in operation payloads. Historical
PREPARING rows without saved requests, or PROCESSING/UNKNOWN rows from older
versions, require reconciliation before that user's queue can advance.

The 60-second Redis lease renews every 20 seconds. Database ownership is checked
under a short user-row lock at each progress commit. Lost ownership stops further
work; in-flight Google requests may still finish. Recovery reuses saved event IDs
and verifies events, rather than assuming there can never be duplicate API calls.
`failed` counts unsuccessful/unconfirmed sync attempts, not proof an event is
absent from Google. This is recovery for app submissions, not continuous syncing
of later edits/deletions made directly in Google Calendar.
