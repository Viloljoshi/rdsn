---
title: "feat: PACS Simulator — study-level queue and webhook-driven status"
type: feat
status: completed
date: 2026-04-02
origin: docs/brainstorms/2026-04-02-002-pacs-simulator-study-queue-webhooks-requirements.md
---

# feat: PACS Simulator — Study-Level Queue & Webhook-Driven Status

## Overview

The PACS simulator was built when the platform processed individual DICOM files. Now that the platform operates at study level, the simulator is misaligned: the send queue shows one row per file (noisy for large studies), and study status relies on polling (slow, chatty). This plan refactors the simulator to track studies as units, replaces polling with Redis pub/sub + SSE push, and updates the frontend accordingly.

## Problem Frame

Two concrete problems (see origin doc):
1. A 200-image CT study produces 200 queue rows instead of 1.
2. Status updates lag by up to several seconds because the browser polls on a fixed interval.

Demo users need the queue and study panel to reflect pipeline progress in real time and at the right granularity.

## Requirements Trace

- R1. Files grouped by `StudyInstanceUID`; one queue entry per study
- R2. Queue entry shows study identifier, file count, overall send status
- R3. Late-arriving files from the same study join the existing queue entry
- R4. One C-STORE association per study (all files through it)
- R5. Fallback to per-file entry for unparseable DICOM
- R6. Platform publishes `{study_instance_uid, alias_id, org_id, status}` on every transition
- R7. PACS sim receives notifications without polling
- R8. Browser study panel updates in real time
- R9. Browser reconnects automatically on SSE drop
- R10. `setInterval` polling loops removed from frontend
- R11. Restore button disabled while restoring; re-enabled on `restored` event

## Scope Boundaries

- No new REST endpoints on the gateway (see origin: scope boundaries)
- No auth on the pub/sub channel or SSE stream
- Best-effort delivery only — missed events corrected on next page load via existing `/api/studies` REST call
- Single shared SSE stream (no per-user isolation)
- No changes to gateway REST API surface

## Context & Research

### Relevant Code and Patterns

- `services/pacs_simulator/app/queue.py` — current per-file queue; background worker thread drains deque
- `services/pacs_simulator/app/main.py` — Flask app factory; all routes; existing gateway proxy pattern
- `services/pacs_simulator/app/config.py` — env-var config pattern to follow
- `services/dicom_scp/dicom_scp/deliver.py` — canonical "one association per study, all files through it" pattern for C-STORE SCU; mirrors what Unit 4 queue worker will do
- `packages/shared/shared/queue_names.py` — existing constants pattern; extend for `STUDY_STATUS_CHANGED`
- `services/dicom_scp/dicom_scp/main.py` — example of Redis connection setup (`redis.ConnectionPool.from_url`, `decode_responses=False`)
- `services/gateway/app/routers/studies.py` — `_mark_delivered()` background task and `upload_restore()` are two of the gateway-side call sites

### Status-Change Call Sites (all must publish)

| Service | Function | Status written | IDs in scope |
|---------|----------|----------------|--------------|
| `dicom_scp/handler.py` ~L169 | `handle_store()` | `receiving` | `org_id`, `study_uid`; `alias_id=None` |
| `dicom_scp/handler.py` ~L219 | `_enqueue_studies()` | `received` | `org_id`, `study_uid`; `alias_id=None` |
| `anon_engine/main.py` ~L64 | `_process_job()` (calls `_update_status`) | `anonymising` | `org_id`, `study_uid`; `alias_id` in scope |
| `anon_engine/main.py` ~L93 | `_process_job()` (calls `_update_anonymised`) | `anonymised` | `org_id`, `study_uid`, `alias_id` all present |
| `gateway/routers/studies.py` ~L177 | `_mark_delivered()` | `delivered` | `org_id`, `alias_id`; needs `study_uid` lookup |
| `gateway/routers/studies.py` ~L416 | `upload_restore()` | `restoring` | `org_id`, `alias_id`; needs `study_uid` lookup |
| `restore_engine/main.py` ~L84 | `_process_zip_restore()` (after `_update_restored`) | `restored` | `org_id`, `alias_id`; needs `study_uid` lookup |
| `dicom_scp/deliver.py` ~L79 | `_process_deliver_job()` (after `_advance_to_delivered`) | `delivered` | `org_id`, `alias_id`; include `study_uid` in job payload |

### Institutional Learnings

- No prior SSE implementation in this codebase — Flask streaming response with generator and `queue.Queue` per client is the standard pattern
- `decode_responses=False` is the established convention across all Redis clients in this repo; the subscriber must match

## Key Technical Decisions

- **Redis pub/sub as transport**: All status-changing services already hold a Redis client. The pacs-simulator only needs to be added to the `backend` docker-compose network to reach Valkey. This avoids HTTP coupling (gateway would need the pacs-sim URL) and keeps the gateway REST surface unchanged. (see origin: key decisions)

- **pacs-simulator joins `backend` network**: Valkey is `internal: true` on the `backend` network. The pacs-simulator must be added to `backend` (alongside its existing `frontend` membership) to subscribe to Valkey pub/sub. The pacs-sim is already a trusted demo-only component, so this is an acceptable blast-radius expansion.

- **Publish at orchestrating level, not inside DB helpers**: DB helper functions (`_update_status`, `_update_restored`, `_advance_to_delivered`) stay pure. The calling function (which already has a Redis client) publishes after the helper returns.

- **`study_instance_uid` for post-anon transitions**: Services that only know `alias_id` at publish time (gateway `_mark_delivered`, `upload_restore`; restore engine) do a single `SELECT study_instance_uid FROM studies WHERE alias_id = $1` before publishing. For the deliver worker, `study_instance_uid` is included in the deliver job payload at gateway enqueue time (gateway already queries the DB for the row; no extra round-trip).

- **`alias_id = None` for pre-anon events**: `receiving` and `received` events carry `alias_id=null` — the alias hasn't been assigned yet. The pacs-sim frontend handles null alias_id gracefully (queue-only update, no study panel link yet).

- **SSE keepalive comments**: The SSE generator yields `: keepalive\n\n` every 15 seconds of inactivity to prevent Gunicorn's 120 s worker timeout from killing idle SSE connections.

- **Thread-safe fan-out**: A module-level `_sse_clients: list[queue.Queue]` list (protected by a `threading.Lock`) holds one `Queue` per connected browser. The Redis subscriber background thread pushes JSON blobs to all queues. Each SSE handler thread pops from its own queue. This is the standard Flask SSE pattern for a single-worker Gunicorn deployment.

- **SSE event shape**: All events arrive as JSON in the `data:` field; the `event:` field identifies type. Two event types: `study_status` (from Redis pub/sub) and `queue_update` (from local send queue worker). Keeping both on the same `/api/events` stream simplifies the frontend.

## Open Questions

### Resolved During Planning

- **Redis pub/sub vs HTTP callback**: Redis pub/sub chosen. (see Key Technical Decisions)
- **Which services publish**: All 8 call sites above. Publish at orchestrating function level.
- **study_instance_uid availability**: Extend DB SELECTs or include in deliver job payload; detailed per-call-site approach above.
- **Flask SSE with Gunicorn threads**: Thread-per-client queue fan-out with keepalives. Works within existing `--workers 1 --threads 4` configuration.

### Deferred to Implementation

- Exact `queue.Queue` timeout value for SSE generator's blocking `get()` call (suggested: 15 s to match keepalive interval)
- Whether to send a synthetic `queue_update` event immediately on `/api/send` POST (so the new study row appears before the C-STORE worker picks it up) or rely on the worker's first `queued` event
- Whether the send queue should publish per-file progress events (`files_sent: N/M`) or only study-level status transitions

## High-Level Technical Design

> *This illustrates the intended approach and is directional guidance for review, not implementation specification.*

```
Browser
  │  GET /api/events (SSE, long-lived)
  │
PACS Simulator (Flask)
  ├─ /api/events ──── generator: pop from client Queue, yield SSE frame
  │                   keepalive: yield `: keepalive` every 15 s
  │
  ├─ events.py
  │   ├─ _sse_clients: list[Queue]  (module-level, lock-protected)
  │   ├─ broadcast(payload)  →  push to all client Queues
  │   └─ _redis_subscriber_thread
  │       └─ redis.subscribe(STUDY_STATUS_CHANGED)
  │           └─ on message → broadcast({"type":"study_status", ...})
  │
  └─ queue.py (refactored)
      ├─ _studies: dict[study_uid → StudyQueueItem]
      └─ _worker_thread
          ├─ pick up study, open one C-STORE assoc, send all files
          └─ on status change → events.broadcast({"type":"queue_update", ...})

Platform services (dicom_scp, anon_engine, gateway, restore_engine)
  └─ on DB status write
      └─ redis.publish(STUDY_STATUS_CHANGED, {"study_instance_uid":…, "alias_id":…, …})
```

## Implementation Units

- [ ] **Unit 1: Shared event publisher**

**Goal:** Add `STUDY_STATUS_CHANGED` channel constant and a thin `publish_study_status()` helper that all platform services can call after a status write.

**Requirements:** R6

**Dependencies:** None

**Files:**
- Modify: `packages/shared/shared/queue_names.py`
- Create: `packages/shared/shared/event_publisher.py`
- Test: `packages/shared/tests/test_event_publisher.py`

**Approach:**
- Add `STUDY_STATUS_CHANGED = "study_status_changed"` to `queue_names.py`
- `publish_study_status(redis_client, *, study_instance_uid, alias_id, org_id, status)` serialises a dict to JSON and calls `redis_client.publish(STUDY_STATUS_CHANGED, payload)`. `alias_id` and `study_instance_uid` may be `None`.
- The helper is fire-and-forget; errors are caught and logged, never raised. A failed publish must never break a status-write code path.

**Patterns to follow:**
- `packages/shared/shared/queue_names.py` — constant style
- `services/dicom_scp/dicom_scp/deliver.py` `_advance_to_delivered` — safe helper that never raises

**Test scenarios:**
- Happy path: `publish_study_status(mock_redis, ...)` → `redis.publish` called with correct channel and JSON payload containing all four fields
- Null alias_id: payload serialises with `"alias_id": null` without error
- Redis raises: exception is caught and logged; no re-raise
- Payload round-trips: JSON deserialises to original dict

**Verification:**
- `publish_study_status` is importable from `shared.event_publisher`
- All four test scenarios pass
- No existing tests broken

---

- [ ] **Unit 2: Instrument all platform status-change call sites**

**Goal:** Every service that writes `status` to the `studies` table now publishes a `STUDY_STATUS_CHANGED` event immediately after the write succeeds.

**Requirements:** R6

**Dependencies:** Unit 1

**Files:**
- Modify: `services/dicom_scp/dicom_scp/handler.py`
- Modify: `services/anon_engine/anon_engine/main.py`
- Modify: `services/gateway/app/routers/studies.py`
- Modify: `services/restore_engine/restore_engine/main.py`
- Modify: `services/dicom_scp/dicom_scp/deliver.py`
- Modify: `services/gateway/app/routers/studies.py` (deliver enqueue — include `study_instance_uid` in job payload)
- Test: existing tests for each service (no new test file, extend existing)

**Approach:**

*dicom_scp handler (receiving, received)*: `handle_store()` has `org_id` and `study_uid`; publish after the upsert. `_enqueue_studies()` has `org_id` and `study_uid`; publish after the `UPDATE … SET status='received'`. Both use `alias_id=None`.

*anon_engine*: `_process_job()` calls `_update_status(anonymising)` then `_update_anonymised(anonymised)`. Publish from `_process_job()` after each call; both `study_uid` and `alias_id` are in scope at that level.

*gateway `_mark_delivered()`*: Add `rdb` (Redis client) and `study_instance_uid` parameters. Caller (`download_anonymised`) extends its existing SELECT to also fetch `study_instance_uid` and passes it in. Publish after the conditional UPDATE inside `_mark_delivered()`.

*gateway `upload_restore()`*: Extend the `SELECT alias_id, status FROM studies` to also fetch `study_instance_uid`. Publish after the `UPDATE … SET status='restoring'` succeeds (i.e., `updated == 1`).

*restore_engine `_process_zip_restore()`*: Add a `SELECT study_instance_uid FROM studies WHERE alias_id = …` near the top of the function (before the existing `_update_to_restoring` call). Publish after `_update_restored()` returns.

*deliver worker job payload*: In `gateway/routers/studies.py` `deliver_study()`, extend the existing `SELECT alias_id, status FROM studies` to also fetch `study_instance_uid`. Include it in the queued job JSON. In `deliver.py` `_process_deliver_job()`, extract `study_instance_uid` from the job dict. Publish after `_advance_to_delivered()` returns successfully.

**Patterns to follow:**
- `services/dicom_scp/dicom_scp/deliver.py` publish after `_advance_to_delivered` — same pattern applies everywhere

**Test scenarios:**
- Happy path (per service): after a mocked DB write, `redis_client.publish` called with `STUDY_STATUS_CHANGED` and correct payload
- `alias_id=None` for receiving/received events: payload has `"alias_id": null`
- Redis error: publish call raises → error logged, status write already committed, caller does not see exception
- Deliver job payload includes `study_instance_uid`: enqueue test asserts field present in job JSON

**Verification:**
- All existing tests in each service pass with the new publish calls mocked
- Each call site's service test asserts `redis_client.publish` was called with the correct channel and status value for its transitions

---

- [ ] **Unit 3: PACS Simulator — Redis subscriber + SSE endpoint**

**Goal:** Add an SSE endpoint (`GET /api/events`) to the pacs-simulator that streams real-time events to the browser. A background thread subscribes to the `STUDY_STATUS_CHANGED` Redis channel and fans out to all connected SSE clients.

**Requirements:** R7, R8, R9

**Dependencies:** Unit 1 (channel constant); pacs-simulator added to `backend` network in docker-compose

**Files:**
- Create: `services/pacs_simulator/app/events.py`
- Modify: `services/pacs_simulator/app/main.py`
- Modify: `services/pacs_simulator/app/config.py`
- Modify: `services/pacs_simulator/pyproject.toml`
- Modify: `docker-compose.yml`
- Test: `services/pacs_simulator/tests/test_events.py`

**Approach:**

`events.py` owns the fan-out infrastructure:
- `_sse_clients: list[queue.Queue]` (module-level, protected by `threading.Lock`)
- `broadcast(payload: dict)` — acquires lock, pushes `json.dumps(payload)` to all queues, removes dead clients
- `_subscriber_thread` — connects to Redis, subscribes to `STUDY_STATUS_CHANGED`, calls `broadcast` on each message. Reconnects with exponential backoff on error.
- `start_subscriber(redis_url: str)` — starts the daemon thread; called from `create_app()`

`/api/events` in `main.py`:
- Creates a `queue.Queue` for this client, registers it in `_sse_clients`
- Returns a `Response` with generator that yields `event: study_status\ndata: {payload}\n\n` for study events and `: keepalive\n\n` on timeout (15 s)
- Deregisters the queue on `GeneratorExit`
- `Content-Type: text/event-stream`, `X-Accel-Buffering: no`, `Cache-Control: no-cache`

`config.py`: Add `REDIS_URL: str = os.environ.get("REDIS_URL", "redis://valkey:6379/0")`

`pyproject.toml`: Add `redis>=5.0` to dependencies

`docker-compose.yml`: 
- Add `backend` network to `pacs-simulator` service
- Add `REDIS_URL: redis://:${VALKEY_PASSWORD}@valkey:6379/0` to environment
- Add `valkey: condition: service_healthy` to `depends_on`

**Patterns to follow:**
- `services/dicom_scp/dicom_scp/main.py` — Redis connection setup (`ConnectionPool.from_url`, `decode_responses=False`)
- `services/gateway/app/routers/studies.py` `download_anonymised` — `StreamingResponse` with generator and `X-Accel-Buffering: no` header pattern

**Test scenarios:**
- Happy path: GET /api/events returns 200 with `Content-Type: text/event-stream`
- Event delivery: push a dict to `broadcast()`, SSE stream yields correctly-formatted `data:` frame
- Keepalive: if no event arrives within 15 s of queue.get timeout, `: keepalive\n\n` is yielded
- Client disconnect: after generator exits, the client's queue is removed from `_sse_clients`
- Subscriber reconnect: if Redis raises on receive, subscriber thread logs error, sleeps, reconnects (verify thread stays alive)
- Multiple clients: `broadcast()` delivers to all registered queues

**Verification:**
- `GET /api/events` on the Flask test client yields `text/event-stream` content
- All test scenarios pass
- `redis` package importable in pacs_simulator virtualenv

---

- [ ] **Unit 4: PACS Simulator — study-level send queue**

**Goal:** Refactor `queue.py` so uploaded DICOM files are grouped by `StudyInstanceUID` into a single queue entry per study. The C-STORE worker sends all files in one association. Status changes are broadcast via `events.broadcast()` for the SSE stream.

**Requirements:** R1, R2, R3, R4, R5

**Dependencies:** Unit 3 (for `events.broadcast`; can be stubbed for isolated testing)

**Files:**
- Modify: `services/pacs_simulator/app/queue.py`
- Modify: `services/pacs_simulator/tests/test_queue.py`

**Approach:**

Replace the flat `_all_items: list[dict]` and `_pending: deque` with:
- `_studies: dict[str, dict]` — keyed by `study_uid`; each value holds `{study_uid, display_name, files: list[bytes], status, error, files_total, files_sent}`
- `_pending_studies: deque[str]` — study UIDs waiting to be sent

`add_study_file(filename: str, data: bytes) -> str`:
1. Parse DICOM from `data` with pydicom; extract `StudyInstanceUID`
2. If unparseable or no StudyInstanceUID: create a synthetic per-file study entry using the filename as UID (R5 fallback)
3. `display_name`: `PatientName` if present, else last 8 chars of StudyInstanceUID
4. If study already exists in `_studies` and status is `queued` or `sending`: append `data` to `files`, increment `files_total`; **do not** re-enqueue to `_pending_studies` (R3)
5. If study is new: create entry at `status=queued`, append UID to `_pending_studies`
6. Call `events.broadcast({"type":"queue_update", ...})` after state change

`get_status() -> list[dict]`: return list of study entries without raw bytes, newest first

`_worker()` sends studies (not individual files):
1. Pop a `study_uid` from `_pending_studies`
2. Set `status=sending`, broadcast
3. Open one C-STORE association (mirror `deliver.py` approach): build AE, add contexts from all files' SOP Class UIDs, `ae.associate()`
4. For each file in `study["files"]`: `assoc.send_c_store(dataset)`. Track per-file progress in `files_sent`, broadcast per-file update if desired (deferred decision)
5. On full success: `status=done`; on first failure: `status=failed`, set `error`
6. `assoc.release()` in try/except (mirrors the fix applied to deliver.py)
7. Broadcast final study status

**Patterns to follow:**
- `services/dicom_scp/dicom_scp/deliver.py` — one association per study, per-file loop, `assoc.release()` in try/except
- Existing `queue.py` `_trim_history()` pattern for capping completed entries

**Test scenarios:**
- Happy path: 3 files with same StudyInstanceUID → 1 queue entry with `files_total=3`
- Multi-study: files from 2 different StudyInstanceUIDs → 2 queue entries
- Late arrival (R3): add file while study is `queued` → `files_total` incremented, no duplicate `_pending_studies` entry
- Fallback (R5): add a non-DICOM blob → creates per-file entry, does not crash
- Worker sends in one association: after `add_study_file` × 3, worker calls `assoc.send_c_store` × 3 on the same mock association
- Worker failure: `send_c_store` returns non-0 status → study `status=failed`, `error` populated
- `broadcast` called: after each status transition, `events.broadcast` invoked with correct `type` and `study_uid`

**Verification:**
- All test_queue.py scenarios pass
- `GET /api/queue` returns one entry for a multi-file study

---

- [ ] **Unit 5: Frontend — replace polling with SSE**

**Goal:** Replace both `setInterval` polling loops (queue status, study status) with an `EventSource` connected to `/api/events`. Handle `study_status` and `queue_update` event types. Restore button disabled from click until `restored` event.

**Requirements:** R8, R9, R10, R11

**Dependencies:** Units 3 and 4

**Files:**
- Modify: `services/pacs_simulator/app/static/index.html`

**Approach:**

Remove both `setInterval` calls. Replace with:

```
const es = new EventSource('/api/events');
es.addEventListener('study_status', (e) => { ... });
es.addEventListener('queue_update',  (e) => { ... });
es.onerror = () => { /* EventSource reconnects automatically per spec (R9) */ };
```

`study_status` handler: find the study row in the DOM by `alias_id`; update the status badge. If `alias_id` is null (pre-anon), update by `study_instance_uid` if visible. Link a send-queue row to its `alias_id` when the first non-null `alias_id` arrives for a known `study_instance_uid`.

`queue_update` handler: find the queue row by `study_uid`; update status badge and file count display.

Restore button (R11):
- On click: immediately set `disabled=true`, text = "restoring…", store `alias_id` in a `_pendingRestore` set
- On `study_status` event with `status=restored` and matching `alias_id`: remove from `_pendingRestore`, re-enable button

Initial page load: still calls `GET /api/studies` and `GET /api/queue` REST endpoints once to populate state before SSE arrives.

**Patterns to follow:**
- Existing `renderStudies()` and `renderQueue()` functions in `index.html` for DOM update patterns
- `EventSource` reconnects automatically (no manual reconnect logic needed — R9 handled by browser)

**Test scenarios:**
- `study_status` event with known alias_id updates the correct row's badge
- `study_status` event with `alias_id=null` and known `study_instance_uid` updates the queue row
- `queue_update` event updates file count and status for the matching queue entry
- Restore button disabled on click; re-enabled when `study_status {status: "restored"}` arrives
- No `setInterval` in page source after change (grep assertion)
- `EventSource` `onerror` does not crash — reconnect is transparent

**Verification:**
- `grep -n setInterval services/pacs_simulator/app/static/index.html` returns 0 matches in the status-polling context
- Manual smoke test: upload a study → queue shows one entry → status updates live → restore cycle completes without page refresh

## System-Wide Impact

- **Interaction graph**: Redis pub/sub subscriber thread in pacs-simulator is a new long-lived connection to Valkey. All platform services now call `redis.publish()` after every status write — this is a fire-and-forget side-effect on existing write paths.
- **Error propagation**: A `redis.publish` failure in any service must never propagate to the caller; wrap in try/except in the publisher helper (Unit 1). A subscriber crash in the pacs-sim must not affect the Flask worker; the subscriber thread restarts itself.
- **State lifecycle risks**: No new persistent state. The SSE fan-out is in-process memory. Browser reconnect fetches current REST state on reconnect — no event replay needed.
- **API surface parity**: `/api/events` is a new endpoint on the pacs-simulator only. No gateway API surface changes.
- **Integration coverage**: End-to-end path (DB write → `redis.publish` → subscriber receives → SSE yield → browser updates) must be smoke-tested manually since unit tests will mock Redis and the SSE generator separately. The key integration risk is the `backend` network addition for pacs-simulator — verified by `docker compose --profile pacs_simulator up` and observing live status updates.
- **Gunicorn thread budget**: With `--threads 4`, a maximum of 4 concurrent SSE connections are supported. Adequate for demo scope; note in operational docs.
- **Unchanged invariants**: All existing REST endpoints (`/api/queue`, `/api/studies`, `/api/send`, `/api/studies/<id>/anonymised`, `/api/studies/<id>/restore`) remain unchanged. The frontend still calls them once on page load for initial state.

## Risks & Dependencies

| Risk | Mitigation |
|------|------------|
| `backend` network addition exposes pacs-sim to DB/MinIO | pacs-sim code never connects to DB or MinIO; blast radius is code-level, not network-level. Acceptable for demo scope. |
| Redis publish errors on hot status-write paths | Publisher helper catches all exceptions; status writes are unaffected |
| Gunicorn 120 s timeout kills idle SSE connections | 15 s keepalive comment from SSE generator; connection survives |
| Late-arriving files race: file added after C-STORE association opens | Worker snapshots `study["files"]` at start of send loop; late files wait for next dequeue or get their own entry if study transitions to `done/failed` |
| `study_instance_uid` SELECT adds latency to deliver/restore/gateway publish | One extra indexed SELECT per status change; negligible at demo scale |
| `decode_responses` mismatch in pacs-sim Redis subscriber | `decode_responses=False` — follow existing repo convention; decode message payload manually with `json.loads(msg["data"])` |

## Documentation / Operational Notes

- `docker-compose.yml` change: pacs-simulator joins `backend` network and gets `REDIS_URL` + `valkey` dependency; update `docs/demo/DEMO_RUNBOOK.md` if it documents the docker-compose network topology
- Gunicorn thread budget: document `--threads 4` SSE connection limit in runbook
- Initial page load still uses REST (`/api/studies`, `/api/queue`) for resilience; SSE provides incremental updates only

## Sources & References

- **Origin document:** [docs/brainstorms/2026-04-02-002-pacs-simulator-study-queue-webhooks-requirements.md](../brainstorms/2026-04-02-002-pacs-simulator-study-queue-webhooks-requirements.md)
- Deliver worker pattern: `services/dicom_scp/dicom_scp/deliver.py`
- Queue constants: `packages/shared/shared/queue_names.py`
- Redis setup: `services/dicom_scp/dicom_scp/main.py`
- Gateway streaming response: `services/gateway/app/routers/studies.py` `download_anonymised`
