# FastAPI Background Task Management System

A small FastAPI service that generates reports and sends notifications as
**background tasks**: each request is acknowledged immediately with
`202 Accepted`, and the slow work finishes after the response has been sent.

## Learning objective

FastAPI's `BackgroundTasks` lets an endpoint schedule a function to run
*after* the HTTP response is delivered:

```python
@router.post("", status_code=202)
async def create_report(report_request: ReportCreate, background_tasks: BackgroundTasks):
    ...                                   # fast: validate, store as "pending"
    background_tasks.add_task(generate_report, report_id, report_type, rows)
    return ReportAccepted(...)            # sent before generate_report starts
```

The task functions (`generate_report`, `send_notification`) are plain `def`
functions. FastAPI runs those in a worker thread, so their blocking
`time.sleep()` never stalls the event loop. The endpoints themselves contain
no blocking work.

## Project structure

```text
background-tasks/
├── app/
│   ├── main.py              # FastAPI app; includes the reports router at /reports
│   ├── schemas.py           # Pydantic request/response models and ReportStatus
│   └── routers/
│       └── reports.py       # background tasks, in-memory state, 4 endpoints
├── tests/
│   ├── conftest.py          # state reset + instant-sleep fixtures
│   ├── test_reports.py      # creation, lifecycle, retrieval, validation
│   ├── test_notifications.py
│   ├── test_app.py          # routing, router registration, OpenAPI, /docs
│   └── test_live_server.py  # real uvicorn server: measures response timing
├── scripts/verify_live.py   # manual end-to-end check against a running server
├── pyproject.toml           # pytest configuration
└── requirements.txt
```

## Installation

Requires Python 3.10+. From this directory:

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
```

## Running the application

```bash
uvicorn app.main:app --reload
```

Interactive API docs: <http://127.0.0.1:8000/docs>

## API endpoints

| Method | Path                          | Purpose                                   | Status    |
|--------|-------------------------------|-------------------------------------------|-----------|
| POST   | `/reports`                    | Create a report and schedule generation   | 202       |
| GET    | `/reports/{report_id}`        | Get a report's status and result          | 200 / 404 |
| POST   | `/reports/notifications`      | Schedule a notification                   | 202       |
| GET    | `/reports/notifications/log`  | List delivered notifications              | 200       |

Invalid or malformed request bodies return `422` with FastAPI's standard
validation detail. Validation rules: `report_type` is a non-blank string
(≤ 100 chars, surrounding whitespace stripped); `rows` is an integer ≥ 1;
`recipient` (≤ 254 chars) and `message` (≤ 2000 chars) are non-blank strings.

## Example requests and responses

Create a report:

```bash
curl -X POST http://127.0.0.1:8000/reports \
  -H "Content-Type: application/json" \
  -d '{"report_type": "sales", "rows": 100}'
```

```json
{
  "report_id": "2bd297a4-1c8a-4043-a5d5-5a4b44825ff7",
  "report_type": "sales",
  "status": "pending",
  "status_url": "/reports/2bd297a4-1c8a-4043-a5d5-5a4b44825ff7"
}
```

The same `status_url` is returned in the `Location` header. Polling
`GET /reports/{report_id}` then returns, over time:

```json
{"report_id": "2bd2…", "report_type": "sales", "rows": 100, "status": "pending",    "result": null, "error": null}
{"report_id": "2bd2…", "report_type": "sales", "rows": 100, "status": "processing", "result": null, "error": null}
{"report_id": "2bd2…", "report_type": "sales", "rows": 100, "status": "complete",
 "result": {"summary": "Sales report generated successfully from 100 rows.",
            "rows_processed": 100, "generated_at": "2026-12-18T02:42:22.165110Z"},
 "error": null}
```

Unknown report: `404 {"detail": "Report 'does-not-exist' not found."}`

Schedule a notification:

```bash
curl -X POST http://127.0.0.1:8000/reports/notifications \
  -H "Content-Type: application/json" \
  -d '{"recipient": "manager@example.com", "message": "Your report is ready."}'
```

```json
{"status": "scheduled", "recipient": "manager@example.com", "message": "Your report is ready."}
```

`GET /reports/notifications/log` (empty: `{"count": 0, "notifications": []}`):

```json
{
  "count": 1,
  "notifications": [
    {
      "notification_id": "7a87fc40-cf1a-4235-b090-f141cc219773",
      "recipient": "manager@example.com",
      "message": "Your report is ready.",
      "delivered_at": "2026-12-18T02:42:23.207422Z"
    }
  ]
}
```

## Background task lifecycle

```text
POST /reports ─► pending ──(~1 s queued)──► processing ──(~1 s work)──► complete
                                                    └── unexpected error ──► failed
```

1. `POST /reports` stores the report as `pending`, schedules `generate_report`
   with `background_tasks.add_task()`, and responds with `202` immediately.
2. After the response is sent, the task calls `time.sleep()` for ~1 s while the
   report is still `pending` (simulating time spent waiting to be picked up).
3. It sets `processing` and calls `time.sleep()` for ~1 s of simulated work.
4. It stores the result and sets `complete`.
5. If an unexpected exception occurs, the report is set to `failed` with a safe
   message; the traceback is written to the server log, never to the client.
   This guarantees a polling client is never left waiting on `processing` forever.

The ~2 s of simulated work is split into two phases on purpose, so that a
client polling `GET /reports/{report_id}` actually observes all three states.
If the task switched to `processing` the instant it started, a poller would
almost never see `pending`.

Notifications follow the same pattern: `send_notification` sleeps ~1 s to
simulate delivery and only *then* appends the record to the log.

Shared state is protected by a single `threading.Lock`, held only while a
value is read or replaced, never while sleeping. Report records are immutable
snapshots replaced as a whole, so a reader never sees a half-updated report.

## Testing

```bash
python -m pytest -v
```

- In-process tests replace the simulated `sleep` with a no-op, so they run
  instantly and deterministically. Lifecycle states are checked by observing
  the stored status *at the moment* the simulated work runs.
- `TestClient` waits for background tasks before returning, so it cannot prove
  the response is sent early. `tests/test_live_server.py` therefore starts a
  real uvicorn server, measures real HTTP response times, and polls to confirm
  every lifecycle state is observable (about 4 s total).

## Verification

With the server running (`uvicorn app.main:app`), in a second terminal:

```bash
python scripts/verify_live.py
```

It prints each POST's response time, every status change observed while
polling (`pending`, then `processing`, then `complete`), and the final result.
The same checks run automatically in `tests/test_live_server.py`, which
asserts the exact `pending → processing → complete` sequence seen by polling.

You can also verify manually in Swagger UI (`/docs`): run `POST /reports`,
then execute `GET /reports/{report_id}` repeatedly with the returned ID.

## Limitations

- **In-memory only**: all reports and notifications are lost on restart.
- **Single process**: state is not shared across multiple uvicorn workers
  (`--workers N`); a report created by one worker is invisible to another.
- **Not a durable job queue**: tasks run inside the web process. If it stops
  mid-task, the work is lost, and there are no retries. Production systems use
  a dedicated queue (e.g. Celery, RQ) for this, which is out of scope here.
- Data grows without bound while the process runs (no cleanup or expiry).
