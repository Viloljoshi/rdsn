---
title: "refactor: Replace Redis Pub/Sub with HTTP Webhooks for Study Status Events"
type: refactor
status: completed
date: 2026-04-02
origin: docs/brainstorms/2026-04-02-003-webhook-transport-requirements.md
---

# refactor: Replace Redis Pub/Sub with HTTP Webhooks for Study Status Events

## Overview

The current study-status push mechanism uses Redis Pub/Sub: backend services call `publish_study_status(redis_client, ...)` which publishes to a Valkey channel, and the pacs-simulator subscribes via a background thread. This requires the pacs-simulator to join the `backend` Docker network solely for Valkey access.

This refactor replaces that transport with plain HTTP POST webhooks: the shared `publish_study_status()` helper POSTs JSON to a configured `PACS_WEBHOOK_URL`, and the pacs-simulator exposes a `POST /api/webhook` endpoint that receives the payload and broadcasts it to connected SSE clients. The SSE browser transport is unchanged.

## Problem Frame

Redis Pub/Sub adds operational complexity (pacs-simulator on backend network, Valkey dependency at startup) and is harder to trace and debug than a direct HTTP call. HTTP webhooks are simpler, visible in logs, and require no broker dependency on the receiving side. (see origin: docs/brainstorms/2026-04-02-003-webhook-transport-requirements.md)

## Requirements Trace

- R1. Backend services POST to pacs-simulator webhook endpoint instead of redis.publish()
- R2. Shared `publish_study_status()` helper makes HTTP POST; callers remove redis_client arg
- R3. PACS_WEBHOOK_URL configured once per service via environment variable
- R4. Webhook payload: study_instance_uid, alias_id, org_id, status (unchanged)
- R5. pacs-simulator exposes POST /api/webhook; broadcasts to SSE clients
- R6. pacs-simulator Redis subscriber thread and Redis dependency removed
- R7. Browser SSE transport (EventSource) unchanged
- R9. Failed webhook POST is logged and swallowed; never blocks the caller

## Scope Boundaries

- SSE `/api/events` endpoint and browser EventSource logic are not touched.
- No authentication on `/api/webhook` (internal demo component).
- No retry or delivery guarantee beyond best-effort (fire-and-forget, same as Redis pub/sub).
- Study-level queue (queue.py) is not changed.
- Gateway REST API surface is not changed.

## Context & Research

### Relevant Code and Patterns

- `packages/shared/shared/event_publisher.py` — current `publish_study_status(redis_client, *, ...)` with fire-and-forget exception swallowing to mirror
- `services/pacs_simulator/app/events.py` — has `broadcast()`, `_sse_clients`, `_sse_lock`; also has `_run_subscriber` / `start_subscriber` to remove
- `services/pacs_simulator/app/main.py` — calls `events.start_subscriber(config.REDIS_URL)` at app startup; has existing route registration pattern to follow for new webhook endpoint
- `services/pacs_simulator/app/config.py` — has `REDIS_URL` to remove
- Callers: 8 call sites across 5 files (gateway/routers/studies.py × 2, anon_engine/main.py × 3, dicom_scp/handler.py × 2, dicom_scp/deliver.py × 1, restore_engine/main.py × 1)
- `docker-compose.yml` pacs-simulator service — currently has `REDIS_URL` env var and `valkey: service_healthy` dependency to remove

### Key Constraint

The `shared` package has no HTTP client dependency (`requests` or `httpx`). To avoid adding one, use Python stdlib `urllib.request` for the webhook POST — adequate for a fire-and-forget JSON call.

## Key Technical Decisions

- **stdlib urllib.request, not requests**: Adding `requests` or `httpx` to the `shared` package just for one fire-and-forget POST would bloat the package's dependency surface. `urllib.request.urlopen` with a JSON `Request` object is sufficient and adds zero dependencies.
- **PACS_WEBHOOK_URL unset = no-op**: When the env var is empty/absent, `publish_study_status` returns immediately without making a network call. This means other services work normally when pacs-simulator is not running (not `--profile pacs_simulator`).
- **Remove redis_client positional arg**: All 8 call sites pass `redis_client` as the first positional arg. The new signature drops it entirely. Call sites change from `publish_study_status(rdb, study_instance_uid=..., ...)` to `publish_study_status(study_instance_uid=..., ...)`.
- **pacs-simulator stays on backend network**: Services on the `backend` network (anon_engine, dicom_scp, restore_engine) need to reach the pacs-simulator to POST webhooks. The pacs-simulator must remain on `backend` even after removing the Valkey dependency.

## Open Questions

### Resolved During Planning

- **What HTTP client to use in shared?** — stdlib `urllib.request`; no new dependency.
- **What happens when pacs-simulator is not running?** — POST fails with `ConnectionRefusedError`, caught by the existing broad `except Exception` block, logged at ERROR, and swallowed. No impact on the calling service.
- **Does PACS_WEBHOOK_URL need to be in all services or just docker-compose?** — Add to each service's docker-compose environment block pointing to `http://pacs-simulator:3002/api/webhook`. Services that don't set it (e.g., in isolated unit tests) hit the no-op path.

### Deferred to Implementation

- Whether to add a `Content-Type: application/json` header explicitly or rely on urllib's default behaviour — check at implementation time.
- Whether `gateway/routers/studies.py` needs to remove a `redis` import entirely or just the `publish_study_status` call site (depends on whether rdb is still used for other things in that file — it is, for BLPUSH queue ops).

## Implementation Units

- [ ] **Unit 1: Swap shared helper to HTTP POST**

**Goal:** `publish_study_status()` sends a JSON HTTP POST to `PACS_WEBHOOK_URL` instead of calling `redis_client.publish()`. Signature removes the `redis_client` positional arg.

**Requirements:** R1, R2, R3, R4, R9

**Dependencies:** None

**Files:**
- Modify: `packages/shared/shared/event_publisher.py`
- Modify: `packages/shared/tests/test_event_publisher.py`

**Approach:**
- New signature: `publish_study_status(*, study_instance_uid, alias_id, org_id, status) -> None`
- Read `PACS_WEBHOOK_URL` from `os.environ` inside the function (not at module import time, so tests can patch env freely)
- If URL is empty/absent: return immediately (no-op)
- Build JSON payload (same fields as today), encode to bytes, create `urllib.request.Request` with `Content-Type: application/json`, call `urllib.request.urlopen(req, timeout=3)`
- Wrap in `try/except Exception` with same `logger.error(..., exc_info=True)` pattern — fire-and-forget exactly like the Redis version
- Remove the `STUDY_STATUS_CHANGED` import (no longer used)
- Remove `redis` from the module entirely

**Patterns to follow:**
- `packages/shared/shared/event_publisher.py` — existing exception-swallowing + logging pattern to preserve verbatim

**Test scenarios:**
- Happy path: PACS_WEBHOOK_URL set, urlopen called with correct URL, JSON body, and Content-Type header
- Happy path: response is not inspected (fire-and-forget — test that urlopen return value is not used)
- Edge case: PACS_WEBHOOK_URL unset/empty → function returns immediately, urlopen never called
- Error path: urlopen raises `URLError` (connection refused) → exception swallowed, logger.error called with exc_info=True
- Error path: urlopen raises generic `Exception` → same swallow-and-log behaviour
- Payload integrity: JSON body round-trips correctly with None values for study_instance_uid and alias_id

**Verification:**
- `packages/shared/tests/test_event_publisher.py` passes with no Redis mock in sight
- `publish_study_status()` accepts no positional arguments and raises `TypeError` if called with one

---

- [ ] **Unit 2: Replace Redis subscriber with webhook receiver in pacs-simulator**

**Goal:** Remove the Redis subscriber thread from `events.py`. Add a `POST /api/webhook` route in `main.py` that receives study status payloads and broadcasts them to SSE clients.

**Requirements:** R5, R6, R7

**Dependencies:** Unit 1 (defines what the webhook payload looks like; no code dependency, but logical sequencing)

**Files:**
- Modify: `services/pacs_simulator/app/events.py`
- Modify: `services/pacs_simulator/app/main.py`
- Modify: `services/pacs_simulator/tests/test_events.py`
- Modify: `services/pacs_simulator/tests/test_routes.py`

**Approach:**
- `events.py`: Delete `_run_subscriber`, `start_subscriber`, `_started`, `_started_lock`, `time` import, `redis` lazy import, and `STUDY_STATUS_CHANGED` import. Keep `broadcast()`, `_sse_clients`, `_sse_lock`, `queue` and `threading` imports as-is — SSE fan-out logic is unchanged.
- `main.py`: Remove `events.start_subscriber(config.REDIS_URL)` call from `create_app()`. Add a new route `POST /api/webhook` that reads `request.get_json()` and calls `events.broadcast(payload)`, returning `{"ok": True}` with 200. The endpoint has no auth (internal only).

**Patterns to follow:**
- Existing route registration in `services/pacs_simulator/app/main.py` — follow the same `@app.route(...)` / `jsonify` pattern
- `broadcast()` call in existing SSE tests — same call from webhook route

**Test scenarios:**
- Happy path: POST `/api/webhook` with valid JSON payload → returns 200 `{"ok": true}`, `broadcast()` called with the parsed dict
- Happy path: broadcast() puts serialised message into all registered SSE client queues
- Edge case: POST `/api/webhook` with empty body or non-JSON → returns 400 (or Flask's default 400 for missing JSON)
- Error path: broadcast() skips a full queue (maxsize reached) without raising
- Integration: POST `/api/webhook` → message appears on SSE stream (end-to-end through broadcast → queue → `/api/events` generator)
- Idempotency: calling `broadcast()` when no SSE clients are connected does not raise

**Verification:**
- `start_subscriber` no longer exists in `events.py`
- `POST /api/webhook` returns 200 and triggers SSE broadcast in integration test
- Existing SSE keepalive and disconnect-cleanup tests still pass

---

- [ ] **Unit 3: Wire callers and infrastructure**

**Goal:** Update all 8 call sites to drop the `redis_client` argument. Update pacs-simulator config and docker-compose to remove Valkey dependency and add `PACS_WEBHOOK_URL`.

**Requirements:** R2, R3, R6 (Valkey dep removal)

**Dependencies:** Unit 1 (new signature must exist before callers change)

**Files:**
- Modify: `services/gateway/app/routers/studies.py`
- Modify: `services/anon_engine/anon_engine/main.py`
- Modify: `services/dicom_scp/dicom_scp/handler.py`
- Modify: `services/dicom_scp/dicom_scp/deliver.py`
- Modify: `services/restore_engine/restore_engine/main.py`
- Modify: `services/pacs_simulator/app/config.py`
- Modify: `docker-compose.yml`
- Modify: `services/gateway/tests/test_studies.py`

**Approach:**
- In each of the 5 service files: remove `redis_client` (or `rdb`) as the first positional argument from every `publish_study_status(...)` call site. Keep all keyword arguments unchanged.
- `gateway/routers/studies.py`: `rdb` is still used for BLPUSH queue ops — do not remove it from function signatures; only remove it from the `publish_study_status(...)` call positions.
- `pacs_simulator/app/config.py`: remove `REDIS_URL` line.
- `docker-compose.yml` pacs-simulator service: remove `REDIS_URL` env var; remove `valkey: condition: service_healthy` from `depends_on`.
- `docker-compose.yml` — add `PACS_WEBHOOK_URL: http://pacs-simulator:3002/api/webhook` to the environment of: `gateway`, `anon-engine`, `dicom-scp`, `restore-engine`. Add it only under the pacs_simulator profile block if docker-compose supports profile-scoped overrides; otherwise add it unconditionally (the no-op path in the helper handles the case when pacs-simulator is not running).
- `gateway/tests/test_studies.py`: remove all `mock_redis.publish.assert_called` assertions (there are no longer any Redis publish calls). The `mock_redis` fixture is still needed for the BLPUSH/LREM queue operations.

**Patterns to follow:**
- Existing call sites in `handler.py` / `deliver.py` — minimal diff, just drop the first argument

**Test scenarios:**
- Happy path: each modified service file's existing tests still pass after removing the redis_client arg (regression coverage)
- Integration: pacs-simulator container starts without REDIS_URL set and without the valkey health dependency
- Edge case: when PACS_WEBHOOK_URL is not set in docker-compose (e.g., non-demo deploy), publish_study_status is a no-op — no exception, no crash

**Verification:**
- `grep -r "redis_client" services/` and `grep -r "publish_study_status(rdb" services/` return no matches
- pacs-simulator `docker-compose` depends_on no longer lists valkey
- All service test suites pass in isolation (run per-service, same as current CI pattern)

## System-Wide Impact

- **Interaction graph:** The only affected cross-service interaction is the new pacs-simulator `/api/webhook` POST. All other service-to-service calls (gateway → auth, gateway → secure-ledger, etc.) are unchanged.
- **Error propagation:** `publish_study_status` exceptions are always swallowed and logged. A dead pacs-simulator produces ERROR log lines but does not affect the pipeline. Same failure mode as the Redis pub/sub version.
- **State lifecycle risks:** None — the webhook carries read-only status data; no DB or queue state is written by the receiver.
- **API surface parity:** `/api/events` SSE endpoint is unchanged. No gateway REST surface changes.
- **Integration coverage:** The Unit 2 integration test (POST webhook → SSE stream) is the critical cross-layer scenario. It exercises `broadcast()` → `_sse_clients` queue → SSE generator without mocks.
- **Unchanged invariants:** The SSE `EventSource('/api/events')` contract seen by the browser is fully preserved. The `queue_update` event from `queue.py` (sent directly via `events.broadcast()` in the queue worker) is also unaffected.

## Risks & Dependencies

| Risk | Mitigation |
|------|------------|
| Services POST to pacs-simulator when it is not running (common in non-demo deploys) | `publish_study_status` swallows `ConnectionRefusedError` — no caller impact. Acceptable per scope. |
| pacs-simulator still needs backend network after Valkey removal | Keep pacs-simulator on `backend` network so dicom_scp/anon_engine/restore_engine can reach it. Document in docker-compose comment. |
| `urllib.request` timeout (3 s) blocks the calling thread briefly on a dead pacs-simulator | 3 s is acceptable for demo scope. Set `timeout=3` to bound it. Note: dicom_scp handler is synchronous; if pacs-simulator is unavailable, each status-change call blocks for 3 s before the exception is swallowed. |
| test_studies.py mock_redis assertions removed prematurely | Verify gateway tests still pass after removing only the `publish` assertions. `mock_redis.rpush` assertions for DELIVER_JOBS/RESTORE_JOBS are unrelated and must stay. |

## Documentation / Operational Notes

- Add a comment in docker-compose.yml explaining why pacs-simulator stays on `backend` despite no longer needing Valkey.
- When PACS_WEBHOOK_URL is unset, `publish_study_status` is a documented no-op — useful for non-demo environments that do not run pacs-simulator.

## Sources & References

- **Origin document:** [docs/brainstorms/2026-04-02-003-webhook-transport-requirements.md](docs/brainstorms/2026-04-02-003-webhook-transport-requirements.md)
- Existing helper: `packages/shared/shared/event_publisher.py`
- SSE infrastructure: `services/pacs_simulator/app/events.py`, `services/pacs_simulator/app/main.py`
- All caller sites: `services/gateway/app/routers/studies.py`, `services/anon_engine/anon_engine/main.py`, `services/dicom_scp/dicom_scp/handler.py`, `services/dicom_scp/dicom_scp/deliver.py`, `services/restore_engine/restore_engine/main.py`
