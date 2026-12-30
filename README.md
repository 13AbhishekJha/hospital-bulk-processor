# Hospital Bulk Processing System

A FastAPI service (plus a web UI) that takes a CSV of hospitals and loads it into the
[Hospital Directory API](https://hospital-directory.onrender.com/docs) as a single
**batch**: every hospital is created with the same `creation_batch_id` (inactive), and once
**all** of them are created, the batch is activated in one call.

| | |
|---|---|
| **Live app (UI)** | <https://hospital-bulk-processor-4tu8.onrender.com/> |
| **Swagger / API docs** | <https://hospital-bulk-processor-4tu8.onrender.com/docs> |
| **Source** | <https://github.com/13AbhishekJha/hospital-bulk-processor> |

> Hosted on Render's free plan: the first request after ~15 min idle can take 30–60 s while it wakes up.

---

## ✅ Implementation status

### Core requirements

| Requirement | Status | Where |
|---|---|---|
| `POST /hospitals/bulk` (multipart CSV `name,address,phone`, phone optional) | ✅ | `app/api/routes.py` |
| Validate CSV, generate UUID batch id | ✅ | `app/services/csv_parser.py`, `app/services/processor.py` |
| `POST /hospitals/` per row with `creation_batch_id` | ✅ | `app/clients/hospital_api.py` |
| `PATCH /hospitals/batch/{id}/activate` once all rows succeed | ✅ | `BulkProcessor._finalise` |
| Response: `batch_id, total_hospitals, processed_hospitals, failed_hospitals, processing_time_seconds, batch_activated, hospitals[{row, hospital_id, name, status}]` | ✅ (plus extra fields) | `app/models.py` |
| Max 20 hospitals per CSV | ✅ (configurable `BULK_MAX_ROWS`) | `csv_parser.py` |
| Python 3.8+, FastAPI, in-memory storage | ✅ | — |
| Web UI | ✅ | `app/static/`, served at `/` |
| Deployed online (Render) | ✅ | `render.yaml`, live URL above |
| Dockerfile + docker-compose.yml | ✅ | repo root |

### ⭐ Bonus / optional tasks — all implemented

| Bonus task | What was built |
|---|---|
| **Performance optimization** | Rows are created **concurrently** with `asyncio.gather`, bounded by a semaphore (`BULK_MAX_CONCURRENCY`, default 10), over one shared, pooled keep-alive `httpx.AsyncClient`. Transient upstream errors (timeouts, network, 408/429/5xx) are retried with **exponential backoff + jitter**; 4xx errors fail fast (no wasted retries). Measured against the live API: **20 hospitals in ~12 s**, versus ~20× the per-request latency if done sequentially. Async mode (`?async=true`) returns `202` immediately so the HTTP request isn't held open. |
| **Progress tracking** | Two channels: a **WebSocket** `WS /ws/bulk/{batch_id}` pushes a full job snapshot on every row state change (`started`, `progress`, `activating`, `finished`, `resumed`, `rolled_back`, plus heartbeats); **polling** `GET /hospitals/bulk/{batch_id}` returns the same snapshot with `progress.percent`. The UI uses the WebSocket and falls back to polling automatically. |
| **Resume capability** | `POST /hospitals/bulk/{batch_id}/resume` retries **only the failed rows** under the **same batch id**, then activates. Before retrying it **reconciles** with `GET /hospitals/batch/{id}`, so a create that succeeded upstream but whose response was lost (timeout) is adopted instead of duplicated. It also handles "all rows created but activation failed" (just re-activates). Plus **rollback**: `DELETE /hospitals/bulk/{batch_id}` deletes the whole batch upstream. |
| **CSV validation** | `POST /hospitals/bulk/validate` validates without creating anything and returns `errors`, `warnings` and a `preview`. Checks: file type and size, UTF‑8 (BOM ok), empty file, header present (case/space-insensitive; header-less files are read as `name,address,phone`), required columns, required values per row, field length, row limit. Warnings: duplicates within the file, unknown columns, unusual phone formats. `POST /hospitals/bulk` runs the same validation and rejects with `422` + row-level details **before** any upstream call. |
| **Comprehensive testing** | **60 tests** (+1 opt-in live E2E) plus a 19-check curl smoke script: CSV parser unit tests; processor unit tests (happy path, partial failure, total failure, resume, lost-response reconciliation, activation failure, rollback, bounded concurrency, progress events, eviction); HTTP client tests with `respx` (retry/backoff, no retry on 4xx, error detail extraction); API integration tests (sync/async, polling, WebSocket, 404/409/413/415/422); and a live end-to-end test against the real API that cleans up after itself. |
| **Dockerization** | `Dockerfile` (slim, non-root user, healthcheck) and `docker-compose.yml` (app service + a `test` profile that runs the suite in a container). |

---

## Quick start

### Local (Python 3.8+)

```bash
cd hospital-bulk-processor
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload --port 8000
```

- UI: <http://localhost:8000>
- Swagger docs: <http://localhost:8000/docs>

> Behind a corporate proxy that blocks `onrender.com`? Start with `HTTP_TRUST_ENV=false`
> so the service ignores the `HTTP(S)_PROXY` variables.

### Docker

```bash
docker compose up --build                       # app on http://localhost:8000
docker compose --profile test run --rm tests    # run the test suite in a container
```

### Deploy to Render

1. Push this repo to GitHub, GitLab or Bitbucket.
2. In the Render dashboard: **New → Blueprint**, connect the repo. Render reads `render.yaml`
   and builds the `Dockerfile` (free plan, 1 instance, health check `/docs`).
   (Or **New → Web Service → Docker** with the same settings.)
3. Open `https://<service-name>.onrender.com`. Demo data is loaded automatically at startup.

Notes: Render injects `PORT` (the container honours it). WebSockets work on Render. Free
instances sleep after ~15 min idle; job history is in memory, so on restart the demo jobs are
rebuilt from the Directory API (other jobs are lost; their hospitals stay upstream).

### Tests

```bash
pytest -q                                            # unit + integration (upstream faked)
RUN_LIVE_TESTS=1 pytest tests/test_live_e2e.py -v    # real API; cleans up via rollback
```

---

## Demo data & API testing

### Seed demo data

The deployed app starts with demo data (`SEED_DEMO_DATA=true` in `render.yaml`). Locally:

```bash
SEED_DEMO_DATA=true uvicorn app.main:app --port 8000
```

or seed a running server at any time with `curl -X POST http://localhost:8000/dev/seed`.
Seeding runs through the normal pipeline, so the data lands both in this service's job store
and in the Hospital Directory API:

| Demo batch | Hospitals | Resulting state | Use it to try |
|---|---|---|---|
| `demo_completed.csv` | 6 | `completed`, all active | job details, **Verify upstream** |
| `demo_austin_network.csv` | 8 (quoted addresses, missing phones) | `completed`, all active | a larger successful batch |
| `demo_recovered_after_resume.csv` | 4 (1 failed on the first pass) | `completed` after one **resume** (`resume_count: 1`) | what a recovered batch looks like |
| `demo_partial_failure.csv` | 4 (1 fails with a simulated 503) | `partially_failed`, batch inactive | **Resume** → `completed` |
| `demo_rolled_back.csv` | 3 | `rolled_back`, deleted upstream | rollback |

**Surviving restarts.** Job history is in memory, so it's wiped whenever the app restarts
(Render free instances restart after sleeping). On startup the seeder therefore first reads the
Directory API, finds the demo batches that already exist there, and **rebuilds the jobs from
them** (same batch ids, statuses taken from upstream). It only creates the batches that are
missing, so restarts don't pile up duplicate hospitals. `POST /dev/seed?reuse=true` does the
same on demand; plain `POST /dev/seed` always creates new batches.

All demo hospitals are named `Demo …`, so `GET /hospitals/directory?search=demo` finds them.

### Sample CSVs (`samples/`)

| File | Shows |
|---|---|
| `hospitals_valid.csv` | 5 valid rows, one without a phone |
| `hospitals_demo_network.csv` | 8 realistic rows, including quoted fields with commas |
| `hospitals_20.csv` | exactly the 20-row limit |
| `hospitals_too_many.csv` | 22 rows → rejected |
| `hospitals_invalid.csv` | missing name, missing address, duplicate row |
| `hospitals_warnings.csv` | valid, but with warnings (odd phone, extra column, duplicate) |
| `hospitals_no_header.csv` | header-less file (read as `name,address,phone`) |
| `hospitals_missing_column.csv` | no `address` column → rejected |

### Ways to call the API (`api-tests/`)

| Tool | File | How |
|---|---|---|
| curl (scripted) | `api-tests/smoke.sh` | `./api-tests/smoke.sh` calls every endpoint and checks the status codes (19 checks, +3 with `CLEANUP=1`). `CLEANUP=1` also rolls back the batches it created; `BASE_URL=...` targets another host. |
| Postman | `api-tests/hospital-bulk-processor.postman_collection.json` | Import it. Set Postman's *Settings → General → Working directory* to this repo so the CSV uploads resolve. Run **0. Setup → Seed demo data** first; batch ids are saved to collection variables automatically. |
| VS Code REST Client / JetBrains | `api-tests/requests.http` | Open it and click *Send Request* on each block, top to bottom. |
| Browser | Swagger UI | <http://localhost:8000/docs>: every endpoint has a *Try it out* button with a file picker. |
| WebSocket | any WS client | `websocat ws://localhost:8000/ws/bulk/<batch_id>` streams live progress. |

Quick curl commands:

```bash
curl -X POST http://localhost:8000/dev/seed
curl -F "file=@samples/hospitals_invalid.csv" http://localhost:8000/hospitals/bulk/validate
curl -F "file=@samples/hospitals_demo_network.csv" http://localhost:8000/hospitals/bulk
curl -F "file=@samples/hospitals_20.csv" "http://localhost:8000/hospitals/bulk?async=true"
curl http://localhost:8000/hospitals/bulk                      # list jobs
curl http://localhost:8000/hospitals/bulk/<batch_id>           # progress
curl -X POST http://localhost:8000/hospitals/bulk/<batch_id>/resume
curl -X DELETE http://localhost:8000/hospitals/bulk/<batch_id> # rollback
curl "http://localhost:8000/hospitals/directory?search=demo"
```

> The Hospital Directory API is shared, so data you create stays there until you roll it back.

---

## API

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/hospitals/bulk` | Upload CSV and process. `?async=true` → `202` + batch id, processed in background |
| `POST` | `/hospitals/bulk/validate` | Validate CSV only (no upstream calls) |
| `GET` | `/hospitals/bulk` | List jobs (newest first) |
| `GET` | `/hospitals/bulk/{batch_id}` | Job status + progress (polling) |
| `POST` | `/hospitals/bulk/{batch_id}/resume` | Retry failed rows, then activate (`?async=true` supported) |
| `DELETE` | `/hospitals/bulk/{batch_id}` | Roll back: delete the batch upstream |
| `GET` | `/hospitals/bulk/{batch_id}/upstream` | What the Directory API holds for this batch |
| `WS` | `/ws/bulk/{batch_id}` | Real-time progress stream |
| `GET` | `/hospitals/directory` | Proxy of the Directory API's `GET /hospitals/` (`?search=`, `?active=`, `?limit=`) |
| `POST` | `/dev/seed` | Load demo batches (`?reuse=true` rebuilds from upstream; see *Demo data & API testing*) |
| `GET` | `/health` | Liveness + upstream reachability |

### Example

```bash
curl -F "file=@samples/hospitals_20.csv" http://localhost:8000/hospitals/bulk
```

```json
{
  "batch_id": "dddf35c7-205d-45ba-b069-7ded57a81ab5",
  "status": "completed",
  "total_hospitals": 20,
  "processed_hospitals": 20,
  "failed_hospitals": 0,
  "processing_time_seconds": 11.878,
  "batch_activated": true,
  "resumable": false,
  "resume_count": 0,
  "error": null,
  "progress": {"total": 20, "completed": 20, "succeeded": 20, "failed": 0, "percent": 100.0},
  "hospitals": [
    {"row": 1, "hospital_id": 14, "name": "Hospital 1", "address": "1 Test Ave",
     "phone": "555-0001", "status": "created_and_activated", "error": null, "attempts": 1}
  ]
}
```

Row statuses: `pending → creating → created → created_and_activated`, or `failed`, or `rolled_back`.
Job statuses: `queued → processing → activating → completed`, or `partially_failed` / `failed`
(both resumable), or `rolled_back`.

Validation failure (`422`):

```json
{"detail": "CSV validation failed",
 "validation": {"valid": false, "total_rows": 3, "max_rows": 20,
   "errors": [{"row": 2, "field": "name", "message": "'name' is required"}],
   "warnings": [], "preview": []}}
```

---

## System design

```
              ┌─────────────── Bulk Processor (this service) ───────────────┐
  CSV ──►  API layer (routes.py)                                            │
           │  validate (csv_parser.py) ──► 422 if invalid, nothing sent      │
           ▼                                                                 │
       BulkProcessor (processor.py) ── JobStore (in-memory + pub/sub) ──► WebSocket / polling
           │  semaphore(N) concurrent creates, retry + backoff               │
           ▼                                                                 │
       HospitalAPIClient (pooled httpx.AsyncClient)                          │
              └─────────────────────────────┬───────────────────────────────┘
                                            ▼
                     Hospital Directory API (onrender.com)
        POST /hospitals/ ×N   →   PATCH /hospitals/batch/{id}/activate
```

**Key decisions**

- **All-or-nothing visibility.** The upstream batch feature keeps hospitals inactive until
  activation. We only activate when *every* row was created, so consumers never see a
  half-imported file. If anything fails, the batch stays inactive and the job is
  `partially_failed`; the user can **resume** (finish it) or **roll back** (delete it).
- **Fail fast on bad input.** The whole CSV is validated before the first upstream call, with
  row- and field-level messages.
- **Duplicate-safe resume.** Upstream create isn't idempotent, so resume reconciles against
  `GET /hospitals/batch/{id}` (matching name + address) before retrying.
- **Bounded concurrency + backoff** protects the free-tier upstream while still being ~N× faster
  than sequential.
- **Layered and testable.** Routes → processor → client; the client is injected, so tests swap in
  an in-memory fake. The store has a small interface so it can be replaced by Redis/Postgres.
- **Sync and async modes.** Sync matches the spec's request/response contract; async (`202`) plus
  WebSocket/polling suits UIs and slow upstreams.

### Scaling notes

State is in memory (allowed by the brief), so run **one worker** per instance. To scale out:
move `JobStore` to Redis (job hash + a pub/sub channel per batch for WebSocket fan-out) and move
background work to a queue (RQ/Celery/Arq) so API pods are stateless. Row cap and concurrency
are env-configurable.

---

## Configuration

| Env var | Default | Meaning |
|---|---|---|
| `HOSPITAL_API_BASE_URL` | `https://hospital-directory.onrender.com` | Upstream API |
| `HTTP_TIMEOUT_SECONDS` | `60` | Per-request timeout (Render cold starts are slow) |
| `HTTP_MAX_RETRIES` | `3` | Retries for transient errors |
| `HTTP_BACKOFF_BASE_SECONDS` | `0.5` | Backoff base (doubles each retry, + jitter) |
| `HTTP_TRUST_ENV` | `true` | Honour `HTTP(S)_PROXY` env vars |
| `BULK_MAX_CONCURRENCY` | `10` | Parallel upstream creates |
| `BULK_MAX_ROWS` | `20` | Max hospitals per CSV |
| `BULK_MAX_UPLOAD_BYTES` | `1048576` | Max upload size |
| `BULK_MAX_JOBS` | `500` | Finished jobs kept in memory |
| `SEED_DEMO_DATA` | `false` (`true` on Render) | Load demo batches at startup, rebuilding them from upstream when they already exist |

## Project layout

```
app/
  main.py                    app factory, lifespan, UI + health
  config.py                  env-driven settings
  models.py                  pydantic schemas, enums
  api/routes.py              REST + WebSocket endpoints
  clients/hospital_api.py    upstream client (pooling, retries)
  services/csv_parser.py     parsing + validation
  services/processor.py      workflow: create → activate, resume, rollback
  services/job_store.py      in-memory jobs + pub/sub
  static/                    UI (index.html, app.js, styles.css, sample.csv)
samples/                     example CSVs (valid, invalid, warnings, 20 rows, too many, ...)
api-tests/                   Postman collection, .http file, curl smoke script
app/services/seed.py         demo data seeder
tests/                       unit, integration, client, live E2E
```

## UI

Open <http://localhost:8000>: drop a CSV → **Validate** (errors / warnings / preview) →
**Process batch** → live progress bar, per-row status table, counters and timing over WebSocket.
Failed batches show **Resume failed rows**; finished batches offer **Roll back batch** and
**Verify upstream** (shows what the Directory API holds and how many are active). A history
panel lists previous batches.
