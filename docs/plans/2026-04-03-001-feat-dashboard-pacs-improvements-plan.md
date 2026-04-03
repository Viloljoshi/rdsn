---
title: "feat: Dashboard & PACS simulator improvements — auto-send, animations, download fix, event accuracy"
type: feat
status: active
date: 2026-04-03
origin: docs/brainstorms/2026-04-03-dashboard-and-pacs-improvements-requirements.md
---

# Dashboard & PACS Simulator Improvements

## Overview

Four improvements to the platform's UI and automation layer:
1. **Auto-send configuration** — three-way toggle (Off / Same PACS / Custom PACS) to automatically deliver anonymised studies via C-STORE.
2. **Processing animation** — pulsing badge for in-progress statuses in the dashboard.
3. **Download bug fix** — dashboard saves ZIP as `.dcm`; should be `.zip`.
4. **PACS simulator event accuracy** — SSE handler only updates badges, not action buttons; needs full row re-render.

## Problem Frame

After initial pipeline integration, the demo workflow has friction: studies sit idle after anonymisation (no auto-delivery option), processing states lack visual feedback, downloads produce misnamed files, and the PACS simulator shows stale action buttons until a manual page refresh. (see origin: docs/brainstorms/2026-04-03-dashboard-and-pacs-improvements-requirements.md)

## Requirements Trace

- R1. Three-way auto-send selector in dashboard Settings (Off / Same PACS / Custom PACS)
- R2. Custom PACS destination fields (AE title, host, port) shown when Custom PACS selected
- R3. Same PACS mode uses source PACS connection info from when study was received
- R4. Auto-send mode + destination config persisted in `platform_settings` table
- R5. Auto-send triggers deliver job after study reaches `anonymised` status
- R6. Off mode = manual delivery only (unchanged behavior)
- R7. Pulsing/glowing animation for in-progress status badges (`anonymising`, `restoring`)
- R8. Animation applies in both study detail page and studies list
- R9. Dashboard download saves as `.zip` not `.dcm`
- R10. PACS simulator download links produce correctly-named ZIP files
- R11. PACS simulator re-renders full row (badge + actions + timestamp) on SSE status change
- R12. New studies appear in PACS simulator promptly via SSE (verify `loadStudies()` fallback works)
- R13. `received` status appears promptly after files are sent

## Scope Boundaries

- Single auto-send mode active at a time — no multi-destination fanout
- No delivery retry/failure UI for auto-send
- No new database tables — reuse `platform_settings`
- No pipeline changes (anon engine, restore engine logic) beyond wiring auto-send
- No changes to the deliver worker itself

## Context & Research

### Relevant Code and Patterns

- **`webhook_config.py` pattern** — `services/gateway/app/webhook_config.py` provides the exact seed/get/update pattern for `platform_settings`. Auto-send config will follow this pattern.
- **`config.py` router** — `services/gateway/app/routers/config.py` provides the REST endpoint pattern for Settings CRUD.
- **Anon engine insertion point** — `services/anon_engine/anon_engine/main.py:387-400` — after `_update_anonymised()` and `publish_study_status()`, before `lrem`. This is where auto-deliver logic goes.
- **Deliver job payload** — `DELIVER_JOBS` queue expects `{org_id, alias_id, study_instance_uid, destination_ae, destination_host, destination_port, actor}` (see `services/gateway/app/routers/studies.py:329-340`).
- **DICOM SCP handler** — `services/dicom_scp/dicom_scp/handler.py:66` has `event.assoc` with `requestor.address` and `requestor.ae_title` for source PACS info.
- **StatusBadge component** — `services/dashboard/src/components/StatusBadge.tsx` already detects `isInProgress` for `anonymising`/`restoring` and renders a spinner. Pulsing animation adds to this.
- **PACS simulator SSE handler** — `services/pacs_simulator/app/static/index.html:435-466` — `handleStudyStatusEvent()` updates badge but not actions cell.

### Institutional Learnings

- Redis→webhook migration (2026-04-02): `publish_study_status()` uses HTTP POST, not Redis pub/sub. The anon engine uses the `PACS_WEBHOOK_URL` env var directly (no dynamic config). This is fine for auto-send since auto-send only pushes to `DELIVER_JOBS`, not webhooks.

## Key Technical Decisions

- **Auto-deliver triggered in anon engine**: The anon engine already has DB access (psycopg2 via `db_factory`) and Redis access. After marking a study `anonymised`, it reads `platform_settings` for auto-send config and pushes to `DELIVER_JOBS` if enabled. No gateway hook needed.
  - *Rationale*: Simplest insertion point. The anon engine is the only code path that transitions to `anonymised`. No new inter-service call needed.

- **Source PACS info stored in `studies` table**: Three new columns (`source_ae_title`, `source_host`, `source_port`) added to `studies`. Populated by the DICOM SCP handler from `event.assoc.requestor`. Required for "Same PACS" mode.
  - *Rationale*: The handler already has `event.assoc` in scope and runs the INSERT/upsert. Adding columns is minimal. A separate table would add joins for no benefit.

- **PACS simulator uses `loadStudies()` on every SSE event**: Instead of surgical DOM updates per row, the SSE handler calls `loadStudies()` on every `study_status` event. This re-renders the full table including action buttons.
  - *Rationale*: Eliminates the entire class of partial-render bugs. The study list is small (demo scope). The gateway call is lightweight. The previous approach of updating only the badge was the root cause of the event accuracy bug.

- **Auto-send config as multiple `platform_settings` keys**: Keys `auto_send_mode`, `auto_send_ae`, `auto_send_host`, `auto_send_port`. Same UPSERT pattern as `pacs_webhook_url`.
  - *Rationale*: Reuses existing table and pattern. No schema changes to `platform_settings` itself.

## Open Questions

### Resolved During Planning

- **Where to trigger auto-delivery?** → Anon engine, after `_update_anonymised()`. It has DB + Redis access already.
- **Does DICOM SCP record source PACS info?** → No. Schema + handler changes needed. `event.assoc.requestor` provides AE title and address; port comes from `event.assoc.requestor.port` (pynetdicom 2.x) or the remote socket info.
- **Surgical DOM update vs `loadStudies()`?** → `loadStudies()` on every event. Simpler and eliminates partial-render bugs.

### Deferred to Implementation

- Exact pynetdicom API for extracting source port (may be `event.assoc.requestor.port` or needs socket introspection). Verify at implementation time.
- Whether the anon engine should cache auto-send config or read from DB each time. Start with DB read per job (simple, correct); cache only if performance is an issue.

## High-Level Technical Design

> *This illustrates the intended approach and is directional guidance for review, not implementation specification. The implementing agent should treat it as context, not code to reproduce.*

```
Auto-send flow after anonymisation:

  Anon Engine                    DB                      Redis
  ──────────                    ──                      ─────
  mark study 'anonymised'  ──→  UPDATE studies
  read auto_send config    ──→  SELECT platform_settings
  if mode == 'same_pacs':
    read source PACS info  ──→  SELECT studies.source_*
    build deliver job
    push to DELIVER_JOBS   ──────────────────────────→  RPUSH
  if mode == 'custom_pacs':
    build deliver job (from platform_settings values)
    push to DELIVER_JOBS   ──────────────────────────→  RPUSH
  if mode == 'off':
    no-op

  Deliver Worker (dicom_scp) picks up job as usual — no changes needed.
```

## Implementation Units

- [ ] **Unit 1: Add source PACS columns to studies schema + DICOM SCP handler**

  **Goal:** Capture source PACS connection info (AE title, host, port) when studies are first received, so "Same PACS" auto-send can use it later.

  **Requirements:** R3

  **Dependencies:** None

  **Files:**
  - Modify: `infra/postgres/ledger/init/01_schema.sql` — add `source_ae_title TEXT`, `source_host TEXT`, `source_port INTEGER` to `studies` table
  - Create: `infra/postgres/ledger/migrations/003_source_pacs_columns.sql` — ALTER TABLE for existing DBs
  - Modify: `services/dicom_scp/dicom_scp/handler.py` — extract source PACS info from `event.assoc` and include in INSERT/upsert
  - Test: `services/dicom_scp/tests/test_handler.py`

  **Approach:**
  - Add three nullable columns to the `studies` CREATE TABLE in `01_schema.sql`
  - Create migration `003_source_pacs_columns.sql` with `ALTER TABLE studies ADD COLUMN IF NOT EXISTS` for each
  - In `handle_store()`, extract `event.assoc.requestor.ae_title` and `event.assoc.requestor.address`. For port, check pynetdicom's association requestor API at implementation time.
  - Add these values to the INSERT statement's column list. On conflict (subsequent files for same study), do NOT update — first file's source info is authoritative.

  **Patterns to follow:**
  - Existing `handler.py` upsert at line 159-174 — extend the INSERT columns
  - Migration pattern: `infra/postgres/ledger/migrations/002_platform_settings.sql`

  **Test scenarios:**
  - Happy path: C-STORE event populates `source_ae_title`, `source_host`, `source_port` in DB for first file of a new study
  - Edge case: Second file for same study does not overwrite source PACS columns
  - Edge case: Missing or unavailable association requestor info → columns remain NULL, no crash

  **Verification:**
  - After sending DICOM files via PACS simulator, `SELECT source_ae_title, source_host, source_port FROM studies` returns non-NULL values

---

- [ ] **Unit 2: Gateway auto-send config module + REST endpoints**

  **Goal:** Create the `auto_send_config.py` module and REST endpoints so the dashboard Settings page can read/write auto-send configuration.

  **Requirements:** R1, R2, R4

  **Dependencies:** None (can run in parallel with Unit 1)

  **Files:**
  - Create: `services/gateway/app/auto_send_config.py` — seed/get/update for auto-send settings
  - Modify: `services/gateway/app/routers/config.py` — add GET/PATCH `/config/auto-send` endpoints
  - Modify: `services/gateway/app/main.py` — import auto_send_config, seed in lifespan
  - Modify: `services/gateway/app/config.py` — add env var defaults for auto-send settings
  - Test: `services/gateway/tests/test_config.py` (create if needed)

  **Approach:**
  - `auto_send_config.py` manages four `platform_settings` keys: `auto_send_mode` (off/same_pacs/custom_pacs), `auto_send_ae`, `auto_send_host`, `auto_send_port`
  - Follow `webhook_config.py` exactly: module-level cache dict, `seed_from_env()` reads DB or seeds defaults, `get()` returns cached dict, `update()` upserts + updates cache
  - `GET /config/auto-send` returns `{mode, destination_ae, destination_host, destination_port}`
  - `PATCH /config/auto-send` accepts the same shape, validates mode enum, updates all four keys
  - `GatewaySettings` in `config.py` gets `auto_send_mode: str = "off"`, `auto_send_ae: str = ""`, `auto_send_host: str = ""`, `auto_send_port: int = 0`

  **Patterns to follow:**
  - `services/gateway/app/webhook_config.py` — identical module structure
  - `services/gateway/app/routers/config.py` — identical endpoint structure

  **Test scenarios:**
  - Happy path: GET returns default config (mode=off)
  - Happy path: PATCH with mode=custom_pacs + destination fields → GET returns updated values
  - Happy path: PATCH with mode=same_pacs → GET returns mode=same_pacs, destination fields empty/ignored
  - Error path: PATCH with invalid mode value → 422
  - Happy path: Config survives service restart (seeded from DB, not env)

  **Verification:**
  - `curl GET /config/auto-send` returns valid JSON with mode field
  - `curl PATCH /config/auto-send` persists and the next GET reflects the change

---

- [ ] **Unit 3: Dashboard Settings page — auto-send UI**

  **Goal:** Add the three-way auto-send selector and conditional destination fields to the dashboard Settings page.

  **Requirements:** R1, R2

  **Dependencies:** Unit 2 (REST endpoints must exist)

  **Files:**
  - Modify: `services/dashboard/src/app/(protected)/settings/page.tsx` — add auto-send config section

  **Approach:**
  - Add a second card below the existing webhook URL card
  - Three-way radio or select: Off / Same PACS / Custom PACS
  - When Custom PACS selected, show three input fields: AE Title, Host, Port
  - SWR fetch of `GET /config/auto-send`, save via `PATCH /config/auto-send`
  - Follow the same loading/saving/success/error state pattern as the webhook URL section

  **Patterns to follow:**
  - Existing webhook URL section in the same file — identical SWR + save pattern

  **Test scenarios:**
  - Happy path: Page loads with current auto-send config from API
  - Happy path: Selecting Custom PACS reveals destination fields; selecting Off or Same PACS hides them
  - Happy path: Save button disabled until a change is made; enabled after change; shows success toast
  - Error path: API error on save shows error message

  **Verification:**
  - Settings page shows auto-send section with three modes
  - Selecting Custom PACS → fill in fields → Save → reload page → values persist

---

- [ ] **Unit 4: Anon engine auto-deliver after anonymisation**

  **Goal:** After marking a study `anonymised`, read auto-send config and conditionally enqueue a deliver job.

  **Requirements:** R5, R6

  **Dependencies:** Unit 1 (source PACS columns), Unit 2 (auto-send config persisted)

  **Files:**
  - Modify: `services/anon_engine/anon_engine/main.py` — add auto-deliver logic after `_update_anonymised()`

  **Approach:**
  - After line 400 (`publish_study_status` for anonymised), read auto-send config from `platform_settings` via `db_factory`
  - If mode == `off`: no-op
  - If mode == `same_pacs`: read `source_ae_title`, `source_host`, `source_port` from `studies` row. If any are NULL, log warning and skip.
  - If mode == `custom_pacs`: read `auto_send_ae`, `auto_send_host`, `auto_send_port` from `platform_settings`. If incomplete, log warning and skip.
  - Construct deliver job payload matching the schema in `gateway/routers/studies.py:329-340`: `{org_id, alias_id, study_instance_uid, destination_ae, destination_host, destination_port, actor: "auto-send"}`
  - `rpush(DELIVER_JOBS, job_payload)`
  - Import `DELIVER_JOBS` from `shared.queue_names`

  **Patterns to follow:**
  - Deliver job payload structure from `services/gateway/app/routers/studies.py:329-340`
  - DB reads via `db_factory` pattern already used throughout `main.py`

  **Test scenarios:**
  - Happy path: mode=custom_pacs with valid destination → deliver job pushed to `DELIVER_JOBS`
  - Happy path: mode=same_pacs with source PACS info in studies row → deliver job pushed with source values
  - Happy path: mode=off → no deliver job pushed
  - Edge case: mode=same_pacs but source columns are NULL → no deliver job, warning logged
  - Edge case: mode=custom_pacs but destination fields incomplete → no deliver job, warning logged
  - Integration: Full flow — upload DICOM → anon completes → deliver job appears in `DELIVER_JOBS` queue

  **Verification:**
  - With auto-send enabled: upload DICOM files → study reaches `anonymised` → deliver job automatically enqueued → study reaches `delivered` without manual intervention

---

- [ ] **Unit 5: Dashboard pulsing badge animation**

  **Goal:** Add a visible pulsing/glowing animation to status badges for in-progress states.

  **Requirements:** R7, R8

  **Dependencies:** None (can run in parallel with Units 1-4)

  **Files:**
  - Modify: `services/dashboard/src/components/StatusBadge.tsx` — add pulse animation for in-progress states

  **Approach:**
  - For `anonymising` and `restoring` statuses, add Tailwind `animate-pulse` class to the badge background, or a custom CSS animation for a subtle glow effect
  - The existing spinner already renders for `isInProgress` when `showSpinner` is true. The pulse adds visual emphasis to the badge itself — both can coexist.
  - Use Tailwind's built-in `animate-pulse` for simplicity, or a custom ring/glow if the default pulse is too aggressive

  **Patterns to follow:**
  - Existing `StatusBadge.tsx` — extend the className logic for `isInProgress`
  - PACS simulator already has `@keyframes pulse` on `.badge-dot` for in-progress states — match the visual language

  **Test scenarios:**
  - Happy path: Badge for `anonymising` status renders with pulse animation class
  - Happy path: Badge for `restoring` status renders with pulse animation class
  - Edge case: Completed statuses (`anonymised`, `delivered`, `restored`) do NOT pulse
  - Edge case: `received` status does NOT pulse (waiting, not processing)

  **Verification:**
  - View study detail page while study is `anonymising` → badge visibly pulses
  - View studies list while study is `restoring` → badge visibly pulses

---

- [ ] **Unit 6: Fix dashboard download file extension**

  **Goal:** Dashboard download produces a correctly-named `.zip` file.

  **Requirements:** R9

  **Dependencies:** None

  **Files:**
  - Modify: `services/dashboard/src/app/(protected)/studies/[aliasId]/page.tsx` — fix `a.download` extension

  **Approach:**
  - Line 84: change `a.download` from `${aliasId}_anonymised.dcm` to `${aliasId}_anonymised.zip`
  - Optionally, parse the `Content-Disposition` header from the response to use the server-suggested filename

  **Patterns to follow:**
  - The gateway already returns `Content-Disposition: attachment; filename="study_{alias_id}.zip"` — the simplest fix is just `.zip`

  **Test scenarios:**
  - Happy path: Download produces a file named `{aliasId}_anonymised.zip`
  - Happy path: Downloaded file is a valid ZIP containing multiple .dcm files

  **Verification:**
  - Click Download → file saves with `.zip` extension → can be unzipped to reveal DICOM files

---

- [ ] **Unit 7: Fix PACS simulator download link filename**

  **Goal:** PACS simulator download links produce correctly-named ZIP files.

  **Requirements:** R10

  **Dependencies:** None

  **Files:**
  - Modify: `services/pacs_simulator/app/static/index.html` — fix download link `download` attribute

  **Approach:**
  - Lines 364 and 369: the `<a>` download links use `download` attribute without a value. The browser will use the server's Content-Disposition filename (`study_{alias_id}.zip`), which is already correct.
  - Verify this works correctly. If the `download` attribute overrides the filename, add an explicit `.zip` name.

  **Patterns to follow:**
  - Gateway returns correct `Content-Disposition` — lean on it

  **Test scenarios:**
  - Happy path: Clicking download link in PACS simulator saves file with `.zip` extension

  **Verification:**
  - Download from PACS simulator → file has `.zip` extension and is a valid ZIP

---

- [ ] **Unit 8: Fix PACS simulator SSE event handler — full row re-render**

  **Goal:** SSE status events re-render the full row (badge + actions + timestamp) so action buttons appear/disappear correctly.

  **Requirements:** R11, R12, R13

  **Dependencies:** None

  **Files:**
  - Modify: `services/pacs_simulator/app/static/index.html` — change `handleStudyStatusEvent()` to call `loadStudies()`

  **Approach:**
  - Replace the surgical DOM updates in `handleStudyStatusEvent()` (lines 435-466) with a call to `loadStudies()`. This re-fetches the full study list from the gateway proxy and re-renders the entire table, including action buttons.
  - Keep the `_pendingRestores` state management — after `loadStudies()` re-renders, check if any pending restores were resolved.
  - Also add a `loadStudies()` call after successful file upload (after `sendFiles()` completes) to ensure new studies appear promptly.
  - Consider debouncing rapid SSE events (multiple status changes in quick succession) with a short delay (200-300ms) to avoid excessive re-renders.

  **Patterns to follow:**
  - Existing `loadStudies()` function already handles the full render cycle
  - Existing `loadQueue()` / `renderQueue()` pattern for the send queue panel

  **Test scenarios:**
  - Happy path: Study transitions from `received` → `anonymising` → `anonymised` — action buttons (Download + Send Back) appear without page refresh
  - Happy path: Study transitions to `delivered` → action buttons remain correct
  - Happy path: Study transitions to `restored` → actions update to show download link
  - Happy path: New study sent via drop zone → appears in studies table within seconds (via SSE + loadStudies)
  - Edge case: Rapid SSE events (anonymising → anonymised in quick succession) → no visual glitching or duplicate renders

  **Verification:**
  - Full lifecycle test: upload DICOM → observe all status transitions in PACS simulator → all action buttons appear correctly at each stage without manual refresh

## System-Wide Impact

- **Interaction graph:** The anon engine gains a new side-effect (conditional deliver job push) after the `anonymised` transition. The deliver worker (in dicom-scp) is unchanged — it processes the same job format.
- **Error propagation:** Auto-deliver failures in the anon engine are logged but do not block the anonymisation flow. The study stays at `anonymised` and can be delivered manually.
- **State lifecycle risks:** If the DB read for auto-send config fails mid-job, the anon engine should log and skip auto-delivery (not crash). The study is already `anonymised` at this point.
- **API surface parity:** New `GET/PATCH /config/auto-send` endpoints follow existing `/config/webhook-url` pattern. Dashboard is the only consumer.
- **Unchanged invariants:** The deliver worker, restore engine, and manual delivery flow are completely unchanged. The deliver job payload schema is identical.

## Risks & Dependencies

| Risk | Mitigation |
|------|------------|
| pynetdicom source port extraction API varies by version | Check at implementation time; fall back to NULL if unavailable |
| Auto-deliver races with association release | The `_update_anonymised()` call already completed before auto-deliver runs; no race with the SCP handler |
| Rapid SSE events cause excessive `loadStudies()` calls | Debounce with 200-300ms delay |
| Source PACS columns NULL for studies received before schema change | "Same PACS" mode skips auto-deliver with a warning — graceful degradation |

## Sources & References

- **Origin document:** [docs/brainstorms/2026-04-03-dashboard-and-pacs-improvements-requirements.md](docs/brainstorms/2026-04-03-dashboard-and-pacs-improvements-requirements.md)
- Related code: `services/gateway/app/webhook_config.py` (config pattern), `services/anon_engine/anon_engine/main.py:387-400` (insertion point)
- Related learning: `docs/solutions/integration-issues/redis-to-http-webhooks-refactor-2026-04-02.md`
