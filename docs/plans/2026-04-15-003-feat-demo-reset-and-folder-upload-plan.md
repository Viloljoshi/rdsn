---
title: Platform-wide demo reset + folder-first upload in PACS Simulator
type: feat
status: completed
date: 2026-04-15
deepened: 2026-04-15
origin: docs/brainstorms/2026-04-15-008-pacs-sim-demo-reset-and-folder-upload-requirements.md
---

# Platform-wide demo reset + folder-first upload in PACS Simulator

## Overview

Two coupled fixes for the end-to-end demo flow:

1. Add a `POST /admin/demo-reset` endpoint on the gateway, guarded by a new `DEMO_MODE` env flag, that wipes study state across the ledger DB, Redis queues, and MinIO buckets. The pacs-sim "Reset demo" button calls it before clearing local worklist, so re-sending the same study actually re-runs the pipeline (unblocks the at-most-once guard in dicom-scp).
2. Make folder upload the primary path in the pacs-sim send panel, and batch multi-file uploads into a single `POST /api/send` so a whole study arrives as one logical operation.

## Problem Frame

See origin: `docs/brainstorms/2026-04-15-008-pacs-sim-demo-reset-and-folder-upload-requirements.md`.

Condensed: When the operator re-sends a study during a demo, dicom-scp logs `"Study ... already past 'receiving' — skipping enqueue (at-most-once guard)"`. The at-most-once guard is correct production behavior, but pacs-sim's "Reset demo" button clears only the simulator's in-process worklist, not the platform DB/Redis/MinIO. Every subsequent send after the first looks silent — the worklist shows the upload happened (`files_received` increments) but all four checkpoints stay at `none` because no pipeline webhooks fire. Separately, operators are missing the "Browse Folder" affordance because it's styled as secondary — they pick one `.dcm` at a time with "Browse Files".

## Requirements Trace

- **R1** Pacs-sim "Reset demo" wipes platform state alongside local worklist → Units 1, 2, 4.
- **R2** Full wipe: ledger `studies` + `alias_mappings`, all Redis job queues + `_processing` queues, all MinIO buckets (`originals`, `anonymised`, `processed`) → Unit 2.
- **R3** Reset path guarded — unreachable unless `DEMO_MODE` is on → Units 1, 2.
- **R4** Reset surface is synchronous enough that the operator knows when it's safe to re-send → Units 2, 4, 7.
- **R5** "Browse Folder" is the primary CTA in the send panel → Unit 6.
- **R6** Drop-zone copy foregrounds whole-study upload → Unit 6.
- **R7** Multi-file upload completes as one user-visible operation → Unit 5.
- **R8** Reset confirmation banner appears before the next upload → Unit 7.

## Scope Boundaries

- Not a per-study reset. Full demo-wide wipe only.
- Not touching the at-most-once guard in dicom-scp. That logic is correct.
- Not clearing audit-log DB. Audit trail is preserved across demo resets by design.
- Not clearing configuration tables (`platform_settings`, `anon_profiles`, `ai_destinations`, `routing_rules`). Those are config, not study state.
- Not auto-regenerating `StudyInstanceUID` client-side. Operators expect the UID they sent to be the one the platform sees.
- Not adding auth/role enforcement to the new endpoint — the `DEMO_MODE` env gate is the single guard (out of scope: admin RBAC).
- Not available in production. If `DEMO_MODE=false`, the endpoint returns 404.

## Context & Research

### Relevant Code and Patterns

- `services/gateway/app/config.py:58` — `allow_internal_destinations: bool = False` is the existing "demo-only with production safety" flag pattern. Mirror its docstring style for `demo_mode`.
- `services/gateway/app/routers/studies.py` — reference implementation for a gateway router that touches DB (asyncpg), Redis, MinIO, and uses `require_admin` dependency. Apply the same DI style.
- `services/gateway/app/minio_client.py` — module-level singleton with `init()` called from lifespan and `get_client()` for DI. New router reuses this.
- `services/gateway/app/redis_client.py` — same pattern; reuse existing accessor.
- `services/gateway/app/db.py` — asyncpg pool accessor. Use existing `acquire()` dependency.
- `packages/shared/shared/queue_names.py` — single source of truth for all 12 queue names. Iterate this list in the reset rather than hardcoding.
- `services/pacs_simulator/app/main.py:209` — existing `/api/worklist/reset` endpoint. Extend to call gateway before local clear.
- `services/pacs_simulator/app/main.py:127` — `request.files.getlist("file")` already handles multi-file POST on the backend. Batch upload is a frontend-only change.
- `services/pacs_simulator/app/auth.py` — existing helper `auth.get_token()` + `auth.reauthenticate()`. Reuse for the gateway call.
- `services/pacs_simulator/app/static/index.html:535` — `accept=".dcm,.zip"` input; `browse-folder-btn` at line 532 — what we're restyling.
- Infra: `infra/postgres/ledger/init/01_schema.sql:13,93` — `studies` and `alias_mappings` table shape (the two PHI-bearing tables we truncate).
- `Makefile` → `make demo-reset` — the existing "nuke volumes and rebuild" path. The new endpoint is the online equivalent: same effect, no container restart.

### Institutional Learnings

- `docs/brainstorms/2026-04-14-002-lumus-demo-strategy-requirements.md` — established the demo-env-only carve-outs pattern; `demo_mode` extends that.
- `docs/demo/DEMO_RUNBOOK.md` — current runbook assumes full volume destroy between runs. This plan obviates that for the common "re-send same study" case.

### External References

Not needed — all patterns exist in-repo with 3+ direct examples each.

## Key Technical Decisions

- **Single gateway endpoint, not per-store endpoints.** One atomic unit for the demo operator. Internal router orchestrates Redis → DB → MinIO; caller sees one HTTP boundary.
  - *Rationale:* pacs-sim is on `frontend` network; it cannot (and must not) reach `backend`/`storage` directly. Gateway is already the single external HTTP seam.
- **Best-effort sequential cleanup with structured result payload, not transactional.**
  - *Rationale:* Four distinct stores (Postgres, Redis, MinIO × 3 buckets) cannot participate in one transaction. Wrapping in 2PC would add complexity for near-zero demo value. Instead, attempt each store in order, collect per-store outcomes, and return a JSON body listing what succeeded and what didn't. Partial success is better than hard-fail for a demo tool.
- **Reset order: Redis FLUSHDB-equivalent first → Postgres TRUNCATE → MinIO bucket purge.** Rationale: flushing queues first stops *new* work from being dequeued into `_processing`; DB truncate invalidates any work workers were about to commit (they fail-soft); MinIO purge happens last so orphaned objects from in-flight work are cleaned up too.
- **Flush by iterating `shared.queue_names`, not `FLUSHDB`.** Respects the single-source-of-truth convention and avoids blowing away any non-pipeline keys (rate-limit counters, session caches) that might exist in the Redis instance.
- **Truncate `studies` and `alias_mappings` only.** Configuration tables (`platform_settings`, `anon_profiles`, `ai_destinations`, `routing_rules`) are preserved — those are demo setup, not demo state.
- **MinIO purge uses `remove_objects` with a recursive list.** The three buckets (`originals`, `anonymised`, `processed`) survive; only their contents are deleted. Avoids re-bootstrapping buckets on next C-STORE.
- **`DEMO_MODE=true` on gateway only, not platform-wide.** The flag lives where the endpoint lives. Workers and other services don't need to know about it — they're unaware the reset happened until they next touch a missing row/object.
- **Audit log is deliberately NOT wiped.** Operators reviewing the demo afterwards still need the event trail. Audit DB is in a separate Postgres instance on its own schema; reset doesn't touch it.
- **Batch upload via single multipart POST, not client-side ZIP.** Flask already handles `getlist("file")`. Avoids adding a client-side zip library and the CPU cost of zipping before sending.
- **Reset completion is synchronous within the endpoint but fire-and-forget from the operator's point of view after banner shows.** Workers mid-job will fail-soft on their next DB/MinIO access; we don't wait for drain. The 2-second operator delay is a UX nicety, not a correctness requirement.
- **Pacs-sim proxies the call through its existing auth pattern.** `auth.get_token()` → `Authorization: Bearer` → retry-once-on-401 via `auth.reauthenticate()`. Matches `/api/studies/<alias>/anonymised` flow.

## Open Questions

### Resolved During Planning

- *Transactional vs. best-effort cleanup?* → Best-effort sequential with per-store result capture (see Key Technical Decisions).
- *Separate batch-upload endpoint or reuse `/api/send`?* → Reuse. The endpoint already accepts multi-file via `getlist`.
- *New `DEMO_MODE` flag or reuse existing?* → New. The closest existing flag (`allow_internal_destinations`) has adjacent but non-identical semantics; overloading it would conflate two different safety gates.
- *Wait for worker drain before returning from reset?* → No. Workers are designed to fail-soft on missing rows. A drain wait would complicate the endpoint and buy little.

### Deferred to Implementation

- *Exact Postgres syntax — `TRUNCATE ... RESTART IDENTITY CASCADE` vs. `DELETE FROM`?* Both work; truncate is faster and resets sequences, but `alias_mappings` has no FKs pointing in, so either is safe. Implementer picks based on what feels idiomatic with asyncpg.
- *Per-bucket object enumeration order?* Implementer decides whether to parallelize the three bucket purges via `asyncio.gather` or keep them sequential. Both are fine at demo scale (at most a few hundred objects per bucket).
- *Exact error-response shape for disabled `DEMO_MODE`?* 404 with the standard `{"error": {"code": "not_found", ...}}` envelope is consistent with FastAPI's default for unmounted routes. Implementer confirms once wired.

## High-Level Technical Design

> *This illustrates the intended approach and is directional guidance for review, not implementation specification. The implementing agent should treat it as context, not code to reproduce.*

```
Operator clicks "Reset demo" in pacs-sim UI
        │
        ▼
pacs-sim /api/worklist/reset
        │  1. POST gateway /admin/demo-reset  (auth bearer)
        ▼
gateway /admin/demo-reset  [guard: require_demo_mode]
        │
        ├─► Redis: for name in queue_names.* → DEL name        ─┐
        ├─► Postgres: TRUNCATE studies, alias_mappings          │─► best-effort; collect
        └─► MinIO: for bucket in (originals, anonymised,        │   {store: ok|error} map
                                  processed) →                  │
                   remove_objects(list_objects(bucket, ...))    ┘
        │
        ▼
Returns {"reset": {"redis": "ok", "db": "ok", "minio": "ok"}}
        │
        ▼
pacs-sim
  2. Clear local worklist + anon-header cache + SSE row state
  3. Broadcast "demo_reset" SSE event to all connected clients
  4. Return the gateway payload to the caller
        │
        ▼
Browser
  • Shows confirmation banner: "Demo reset — platform is clean"
  • Re-sending the same study now runs the full pipeline end-to-end
```

For the batch-upload path:

```
Operator selects folder (N files) or drags ZIP
        │
        ▼
sendFiles(files):
  single FormData with N "file" entries → POST /api/send
        │
        ▼
Flask request.files.getlist("file") → loops to queue.add_study_file
  (ZIP entries extracted server-side; existing code path unchanged)
        │
        ▼
loadWorklist()  (now guaranteed fresh regardless of SSE timing)
```

## Implementation Units

- [x] **Unit 1: Add `demo_mode` setting + `require_demo_mode` dependency**

**Goal:** Introduce the `DEMO_MODE` env flag on gateway and a reusable FastAPI dependency that 404s when it's off. All subsequent routes plug into this dependency.

**Requirements:** R3

**Dependencies:** None

**Files:**
- Modify: `services/gateway/app/config.py` — add `demo_mode: bool = False` with "must remain False in production" docstring, mirroring `allow_internal_destinations` (line 58).
- Modify: `services/gateway/app/dependencies.py` — add `require_demo_mode` dependency. On off state, raise `HTTPException(status_code=404)` with the standard error envelope.
- Modify: `.env.example` — add `DEMO_MODE=false` with inline comment explaining demo-env usage.
- Modify: `docker-compose.yml` — add `DEMO_MODE: "true"` to the gateway service `environment:` block (the compose stack is the demo stack).
- Test: `services/gateway/tests/test_dependencies.py` (add new test cases if file exists, else co-locate with nearest relevant test file).

**Approach:**
- Keep the dependency stateless; it re-reads settings via `lru_cache`-backed factory (same pattern as `_gateway_settings()` in `studies.py:42`).
- No new imports in callers — the dependency signature is identical to `require_admin`.

**Patterns to follow:**
- `services/gateway/app/config.py:58` (the `allow_internal_destinations` flag shape).
- `services/gateway/app/dependencies.py` — match `require_admin` signature and error envelope.

**Test scenarios:**
- *Happy path* — `demo_mode=True`: dependency returns without raising; downstream route handler proceeds.
- *Error path* — `demo_mode=False` (default): dependency raises 404 with `{"error": {"code": "not_found", ...}}` envelope, not 403. The endpoint must be indistinguishable from a nonexistent route in production.
- *Error path* — missing `DEMO_MODE` env var: settings default of `False` applies; behaves identically to explicitly disabled.

**Verification:**
- `uv run pytest services/gateway -k demo_mode` passes.
- With `DEMO_MODE` unset, `curl -I http://localhost:8000/admin/demo-reset` returns 404 (even before Unit 2's route exists it 404s, which is the intended baseline).

---

- [x] **Unit 2: New `admin` router with `POST /admin/demo-reset`**

**Goal:** Implement the single endpoint that orchestrates the three-store cleanup and returns a structured result.

**Requirements:** R1, R2, R3, R4

**Dependencies:** Unit 1

**Files:**
- Create: `services/gateway/app/routers/admin.py`
- Modify: `services/gateway/app/main.py` — register the new router with `app.include_router(admin.router)`.
- Test: `services/gateway/tests/test_admin_demo_reset.py`

**Approach:**
- Router prefix: `/admin`. Single route: `POST /demo-reset`.
- Route signature uses three DI dependencies: asyncpg connection, Redis client, MinIO client — same style as `studies.py` handlers.
- Body: none. Response: `{"reset": {"redis": <"ok"|"error: <msg>">, "db": <...>, "minio": <...>}}` with overall HTTP status 200 if any store succeeded, 500 only if all three failed.
- Cleanup sequence (sequential, try/except per store so one failure doesn't abort the others):
  1. **Redis**: iterate `shared.queue_names` constants; `DEL` each. Do NOT `FLUSHDB`. The `STUDY_STATUS_CHANGED` constant still lives in `queue_names.py` but the channel is no longer used on the live wire (removed in the 2026-04-02 Redis→HTTP webhook refactor — see `docs/solutions/integration-issues/redis-to-http-webhooks-refactor-2026-04-02.md`). `DEL` on an unused key is a harmless no-op; we iterate the whole module for consistency rather than cherry-picking.
  2. **Postgres**: single `TRUNCATE studies, alias_mappings RESTART IDENTITY` on a fresh connection from the pool. **No `CASCADE` needed** — a grep of `infra/postgres/ledger/` confirms no FK points INTO either table. `studies` has outbound FKs to `routing_rules` and `ai_destinations`, both of which survive the reset, so outbound integrity is preserved automatically.
  3. **MinIO**: for each of the three buckets, call `list_objects(recursive=True)` and pipe into `remove_objects`. Collect any per-object errors into a short summary string; bucket-level result is "ok" unless the list call itself fails.
- Log a structured `demo_reset_completed` event at the end with the result map (audit trail even though the audit DB isn't touched).

**Patterns to follow:**
- `services/gateway/app/routers/studies.py` — router file structure, `APIRouter(prefix=...)` with dependency list, error envelope, log style.
- `services/gateway/app/routers/results.py` — structured JSON response with nested result map (similar shape to what we're returning).

**Test scenarios:**
- *Happy path* — `demo_mode=True` + seeded studies + seeded Redis keys + seeded MinIO objects: endpoint returns 200 with all three result keys = `"ok"`; subsequent `GET /studies` returns empty list; Redis queues are empty; MinIO buckets are empty but still exist.
- *Edge case* — all stores already empty: endpoint returns 200 with all three `"ok"`; no errors on empty list operations.
- *Error path* — Postgres connection pool exhausted: endpoint returns 200 with `redis: "ok"`, `db: "error: <msg>"`, `minio: "ok"` (partial success). Response status is 200 because Redis + MinIO succeeded.
- *Error path* — all three stores fail (mocked): endpoint returns 500 with all three keys showing error messages.
- *Error path* — `demo_mode=False`: endpoint returns 404 via the Unit 1 dependency (route never reaches its handler body; assert via mock that cleanup functions were NOT called).
- *Integration* — after a successful reset, a subsequent C-STORE of the same study re-enters `receiving` status (no at-most-once guard hit). This is the end-to-end outcome the whole plan exists to deliver; covered here because it's the cleanest integration seam.

**Verification:**
- `uv run pytest services/gateway/tests/test_admin_demo_reset.py` passes.
- Manual: with the stack up, `curl -X POST -H "Authorization: Bearer $TOKEN" http://localhost:8000/admin/demo-reset` followed by re-sending the same study via pacs-sim causes all four checkpoints to progress to done.

---

- [x] **Unit 3: Optional `auth` dependency on `POST /admin/demo-reset`**

**Goal:** Decide whether the endpoint sits behind the existing JWT auth (like `/studies`) or is unauthenticated (gate = `DEMO_MODE` only).

**Requirements:** R3

**Dependencies:** Unit 2

**Files:**
- Modify: `services/gateway/app/routers/admin.py`
- Test: `services/gateway/tests/test_admin_demo_reset.py` (add auth scenario)

**Approach:**
- Default to requiring the standard bearer token (`Depends(get_current_user)`), matching every other non-health gateway route.
- Rationale: pacs-sim already has an auth flow and uses bearer tokens for `/studies`. Mirroring that keeps the wire contract consistent.
- If in implementation this blocks the pacs-sim flow (e.g., due to token scope issues), the implementer may drop to a demo-only unauthenticated route — but `DEMO_MODE=false` still 404s everything, so the functional guard is preserved.

**Patterns to follow:**
- `services/gateway/app/routers/studies.py:48` — `dependencies=[Depends(get_current_user)]` on the router.

**Test scenarios:**
- *Happy path* — valid bearer token + `demo_mode=true`: 200 ok.
- *Error path* — no bearer token + `demo_mode=true`: 401 (standard auth rejection).

**Verification:**
- Pacs-sim's proxy call (Unit 4) succeeds end-to-end.

---

- [x] **Unit 4: Pacs-sim `/api/worklist/reset` proxies gateway demo-reset**

**Goal:** Pacs-sim's existing reset endpoint calls gateway first, then clears its own in-process state. Returns a combined result to the browser.

**Requirements:** R1, R4

**Dependencies:** Units 2, 3

**Files:**
- Modify: `services/pacs_simulator/app/main.py` — extend the `reset_worklist` handler (around line 210).
- Test: `services/pacs_simulator/tests/test_routes.py` (or nearest route-level test file).

**Approach:**
- Before calling `_worklist_mod.reset()` / `scp.reset()` / `_anonymised_header_cache_clear()`, call the gateway with the same `_auth_headers()` + retry-on-401 pattern as `_proxy_stream`.
- Collect the gateway's result JSON. If the gateway returns 404 (`DEMO_MODE=false`), fall back to local-only reset and return `{"ok": True, "platform_reset": false, "reason": "demo_mode_disabled"}`.
- On any other non-2xx response, still do local reset (don't strand the operator with half a reset) but surface the gateway error in the response: `{"ok": True, "platform_reset": false, "reason": "<gateway message>"}`.
- Success response: `{"ok": True, "platform_reset": true, "stores": {...gateway_result_map...}}`.

**Patterns to follow:**
- `services/pacs_simulator/app/main.py:240` — `_proxy_stream` for the retry-on-401 pattern; adapt for POST (no body, different response handling).

**Test scenarios:**
- *Happy path* — gateway returns 200 with all stores ok: pacs-sim response is `{"ok": true, "platform_reset": true, ...}`; local worklist is empty; `worklist.snapshot()` returns `[]`.
- *Happy path* — gateway returns 200 with partial success: `platform_reset: true` but `stores` map shows which failed.
- *Edge case* — gateway returns 404 (demo mode off): `platform_reset: false, reason: "demo_mode_disabled"`; local state still cleared.
- *Error path* — gateway unreachable (requests.ConnectionError): `platform_reset: false, reason` contains the error; local state still cleared.
- *Error path* — 401 on first attempt, 200 on retry: single response returned; `auth.reauthenticate` called exactly once.

**Verification:**
- `uv run pytest services/pacs_simulator -k reset` passes.
- End-to-end: clicking "Reset demo" in the browser clears the worklist AND allows re-sending the same study to re-run the pipeline.

---

- [x] **Unit 5: Batch multi-file upload in the frontend**

**Goal:** Replace the sequential-POST loop in `sendFiles()` with a single `FormData` that attaches all files at once.

**Requirements:** R7

**Dependencies:** None (pure frontend; backend already accepts multi-file)

**Files:**
- Modify: `services/pacs_simulator/app/static/index.html` — `sendFiles` function around line 697.
- Test: `services/pacs_simulator/tests/test_index_html.py` — extend existing smoke-test set.

**Approach:**
- Build one `FormData`; loop over files calling `fd.append('file', file)`; single `fetch('/api/send', { method: 'POST', body: fd })`.
- Keep the existing `loadWorklist()` call after the POST settles (added in prior work) and the 600 ms panel auto-collapse.
- On network error, show a banner and do NOT swallow it silently like the previous loop did.

**Patterns to follow:**
- Existing Flask endpoint at `services/pacs_simulator/app/main.py:125` already loops over `getlist("file")`; no backend change needed.
- Existing `showBanner` helper for error surfacing.

**Test scenarios:**
- *Happy path* — 5 files selected via Browse Folder: single request sent; `queued` count in response is 5; all five rows for the same study merge into one worklist row via `add_study_file`'s StudyInstanceUID grouping.
- *Edge case* — 100+ files (simulated in a `test_index_html.py` smoke test using JSDOM or simple string parse): single POST still constructed; no for-loop of fetch calls visible in the source.
- *Edge case* — empty `files` array: function exits without posting.
- *Error path* — fetch rejects (simulated): error banner appears; panel does not auto-collapse; worklist is not falsely refreshed.

**Verification:**
- `uv run pytest services/pacs_simulator/tests/test_index_html.py` passes.
- Manual: dragging a folder of ~20 DICOM files produces exactly one network request in devtools and one worklist row with `files_received: 20`.

---

- [x] **Unit 6: Folder-first send panel UX**

**Goal:** Make "Browse Folder" the visually primary call-to-action and update drop-zone copy.

**Requirements:** R5, R6

**Dependencies:** None

**Files:**
- Modify: `services/pacs_simulator/app/static/index.html` — send panel markup around lines 517–539.
- Test: `services/pacs_simulator/tests/test_index_html.py` — add assertions on button order/class + drop-zone copy.

**Approach:**
- Swap button order in the markup: "Browse Folder" appears first, with `btn btn-primary` classes. "Browse Files" becomes second with `btn btn-secondary`.
- Update `drop-title` text to "Drop a DICOM study folder or ZIP here".
- Update `drop-hint` text to "Supports whole studies, individual DICOM files, or ZIP archives".
- Do NOT change the underlying `<input>` elements or their event wiring — only visual/text.

**Patterns to follow:**
- Existing button classes `btn btn-primary` / `btn btn-secondary` are already defined in the stylesheet.

**Test scenarios:**
- *Happy path* — rendered HTML contains `browse-folder-btn` with class including `btn-primary` and comes before `browse-files-btn` in DOM order.
- *Happy path* — drop-title text matches "Drop a DICOM study folder or ZIP here".
- *Happy path* — clicking each button still fires the correct file input's `.click()` (no regression in wiring).

**Verification:**
- `uv run pytest services/pacs_simulator/tests/test_index_html.py` passes.
- Manual: the "Browse Folder" button reads as the primary action at a glance; drop zone text foregrounds whole-study uploads.

---

- [x] **Unit 7: Reset confirmation + failure banners**

**Goal:** After the reset response returns, show an unambiguous success or failure banner so the operator knows the platform state before re-sending.

**Requirements:** R4, R8

**Dependencies:** Unit 4

**Files:**
- Modify: `services/pacs_simulator/app/static/index.html` — `btn-reset-demo` click handler around line 717.
- Test: `services/pacs_simulator/tests/test_index_html.py` — new smoke assertion.

**Approach:**
- Inspect the response body:
  - `platform_reset: true` → green success banner "Demo reset — platform is clean" (fades after 4 s).
  - `platform_reset: false, reason: "demo_mode_disabled"` → amber warning banner "Local view cleared. Platform demo mode is off, so the pipeline state was NOT wiped" (persists until dismissed or next successful action).
  - Other failure modes → red error banner with the `reason` text.
- Reuse the existing `banner-slot` + `showBanner` helper; add a `showBanner(msg, level)` overload where `level ∈ {"success", "warn", "error"}`.

**Patterns to follow:**
- Existing `showBanner` at the bottom of the script block.
- Existing banner CSS in the head (`.banner.error`, `.banner.success`, `.banner.warn` — add the missing variants if absent).

**Test scenarios:**
- *Happy path* — response `{platform_reset: true}`: success banner text appears.
- *Edge case* — response `{platform_reset: false, reason: "demo_mode_disabled"}`: warn banner text appears and includes guidance about flipping the flag.
- *Error path* — fetch rejects: red error banner with the exception message.

**Verification:**
- `uv run pytest services/pacs_simulator/tests/test_index_html.py` passes.
- Manual: toggling `DEMO_MODE` between `true` / `false` in `docker-compose.yml` + restarting gateway produces the correct banner for each state.

## System-Wide Impact

- **Interaction graph:** The new endpoint touches three infra stores (Postgres, Redis, MinIO) that every worker reads/writes from. Workers mid-flight (`anon_engine`, `forward_engine`, `restore_engine`, `result_engine`) will fail-soft on their next DB write when their study row disappears. Confirmed pattern at `services/anon_engine/anon_engine/main.py:261` — `except Exception: logger.exception(...); return ...safe_fallback` is the house style for every worker's per-job block. No worker changes required.
- **Error propagation:** Gateway endpoint returns partial success. Pacs-sim surfaces this in the banner. Workers log-and-continue on missing rows. No alerts fire because this is a demo-only code path.
- **State lifecycle risks:** In-flight jobs at reset time: (a) if still in a `_processing` queue entry — flushed; worker finishes or fails independently. (b) If already mid-SQL — SQL will succeed or fail based on timing; ledger may end up with a spurious row written after truncate. This is acceptable for a demo tool; a subsequent reset (or the next C-STORE of a new study) clears it.
- **API surface parity:** The pacs-sim UI is the only consumer. No other frontend talks to this endpoint.
- **Integration coverage:** Unit 2's integration test (re-sending the same study after reset re-enters the pipeline) is the critical end-to-end check. Without it, the whole feature is theater.
- **Unchanged invariants:**
  - Audit log DB is never touched by this endpoint.
  - Configuration tables (`platform_settings`, `anon_profiles`, `ai_destinations`, `routing_rules`) are never touched.
  - MinIO buckets themselves are preserved (only contents cleared) so dicom-scp's first write after reset does not need to re-create them.
  - The at-most-once guard in dicom-scp is untouched. Reset makes the guard irrelevant for re-sends; it doesn't remove the guard.
  - In production (`DEMO_MODE=false` default), the endpoint 404s. Nothing about production behavior changes.

## Risks & Dependencies

| Risk | Mitigation |
|------|------------|
| Operator forgets to set `DEMO_MODE=true` in a fresh clone → Reset demo silently does local-only clears | Unit 7's amber banner explicitly tells them "Platform demo mode is off" when it happens. `.env.example` documents the flag. |
| Worker races reset and commits a stale `studies` row | Accepted. Demo-tool scope; next reset / study clears it. Alternative (pause workers) adds complexity disproportionate to risk. |
| Truncating `alias_mappings` without truncating `studies` (or vice versa) leaves dangling references | Both truncated in one statement. Confirmed: no FK points INTO either table (`grep REFERENCES infra/postgres/ledger`). Outbound FKs on `studies` (to `routing_rules`, `ai_destinations`) point to tables we don't truncate, so integrity holds in both directions. |
| C-STORE arrives during the reset window and inserts a `studies` row after Postgres truncate completes | Accepted. Race window is tiny (the order: Redis flush → DB truncate → MinIO purge means dicom-scp's insert would survive, but without matching MinIO objects or queue entries). Self-heals on next reset. Not worth adding worker-pause plumbing for a demo tool. |
| `remove_objects` rate-limited or partial on large MinIO state | Demo state is small (hundreds of objects); acceptable for demo scope. |
| Someone enables `DEMO_MODE=true` in production | The flag lives only in the gateway service's env; the project CLAUDE.md and `.env.example` docstring flag this explicitly. Review-time concern, not plan concern. |
| Browser sends 100+ files in a single multipart POST exceeding `MAX_CONTENT_LENGTH` (600 MB) | Existing limit is high enough for any demo study. If exceeded, Flask returns 413 and Unit 5's error banner surfaces it. |

## Documentation / Operational Notes

- Update `docs/demo/DEMO_RUNBOOK.md` to point to "Reset demo" button instead of `make demo-reset` for the common re-send case.
- Add a short note in `services/gateway/README.md` (if present) documenting `DEMO_MODE`.
- No migration required — no new tables, no schema changes.

## Sources & References

- **Origin document:** [docs/brainstorms/2026-04-15-008-pacs-sim-demo-reset-and-folder-upload-requirements.md](../brainstorms/2026-04-15-008-pacs-sim-demo-reset-and-folder-upload-requirements.md)
- Related code:
  - `services/gateway/app/config.py:58` (demo-only flag pattern)
  - `services/gateway/app/routers/studies.py` (router style)
  - `services/pacs_simulator/app/main.py:127` (existing multi-file `getlist`)
  - `packages/shared/shared/queue_names.py` (queue enumeration)
  - `infra/postgres/ledger/init/01_schema.sql:13,93` (tables to truncate)
- Related prior plans:
  - `docs/plans/2026-04-15-002-feat-pacs-sim-worklist-demo-ui-plan.md` — delivered the worklist UI this plan extends.
  - `docs/plans/2026-04-15-001-feat-pacs-sim-upload-fix-ai-vendor-ui-plan.md` — upload/drag-drop fixes this plan further refines.
