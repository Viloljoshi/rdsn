---
title: "feat: PACS Simulator Worklist-Style Demo UI"
type: feat
status: completed
date: 2026-04-15
origin: docs/brainstorms/2026-04-15-007-pacs-sim-worklist-demo-ui-requirements.md
---

# feat: PACS Simulator Worklist-Style Demo UI

## Overview

Replace the PACS Simulator's four-panel UI (Send / Queue / Received Results /
Studies) with a single worklist-style interface that narrates the full pipeline
in one view — one row per study, with four lifecycle checkpoints (Sent → Anon →
AI → Result), a clickable row detail that shows original-vs-anonymised DICOM
tags (PHI stripped proof), and the AI vendor's Structured Report inline. All
changes are inside the `pacs-simulator` service; no backend / platform changes.

## Problem Frame

See origin document. Short version: the end-to-end pipeline works, but the
PACS Simulator UI does not visually narrate the story a demo audience needs to
follow — four disconnected panels with no link between "study I just sent" and
"report that came back", no way to prove PHI was actually stripped, and no way
to show what the AI vendor reported.

## Requirements Trace

- R1–R4. Single worklist page with a sticky toolbar (`+ Send Study`,
  `Refresh`, `Reset demo`) and a study count. (see origin R1–R4)
- R5–R9. One row per study, keyed by Study Instance UID, with columns:
  Patient / Accession / Study Date / Modality / Files / Sent / Anon / AI /
  Result / Updated. Rows newest-first. Live updates via SSE. (see origin R5–R9)
- R7. Parse full DICOM header tag set on upload; cache in-process only. Never
  send back to the gateway. (see origin R7)
- R8. Four-checkpoint lifecycle mapped to platform statuses, with the AI
  checkpoint derived from available signals (see Key Technical Decisions).
  (see origin R8)
- R10–R11. Accordion row detail panel with three sections: Study info /
  Anonymisation Proof / AI Report. (see origin R10–R11)
- R12–R14. Side-by-side Original-vs-Anonymised DICOM tag table, lazy-fetched
  on first open, cached per-row for the session. (see origin R12–R14)
- R15–R16. Parse Basic Text SR ContentSequence TextValue in the pacs-sim SCP;
  display report text + source AE + SR generation time in the AI Report
  section. (see origin R15–R16)
- R17. "Download anonymised DICOM" action in the row detail. (see origin R17)
- R18–R20. Live checkpoint transitions, graceful empty state, resilience to
  partial failures. (see origin R18–R20)

## Scope Boundaries

- No platform backend changes — gateway, audit log, event_publisher, SSE
  emitter coverage, and the StudyStatus enum are used as-is.
- No AI Vendor Simulator changes.
- No Dashboard (Next.js) changes.
- No DICOM viewer / image rendering.
- No filter / sort / search UI in this pass.
- No persistence across container restarts.

## Context & Research

### Relevant Code and Patterns

- `services/pacs_simulator/app/main.py` — Flask app factory, gateway proxy
  helpers (`_proxy_get`, `_proxy_stream`), existing `/api/send`,
  `/api/studies`, `/api/studies/<id>/anonymised`, `/api/webhook`,
  `/api/events` routes. Follow the same app-factory + module-state pattern.
- `services/pacs_simulator/app/queue.py` — DICOM header parsing on upload
  already extracts `StudyInstanceUID` + `PatientName`; extend to full tag set
  inside the same lock-protected insertion path (`add_study_file`,
  `add_study_files_batch`).
- `services/pacs_simulator/app/scp.py` — SCP `handle_store` already builds
  `entry` dict with filename/timestamp/SOP class and broadcasts
  `result_received` SSE; extend with SR-text extraction and StudyInstanceUID
  linkage.
- `services/pacs_simulator/app/events.py` — Single `broadcast(payload)`
  helper used by every SSE event. All new worklist events go through it.
- `services/ai_vendor_simulator/ai_vendor_simulator/main.py::_build_sr` —
  Reference for the SR structure we're parsing: `ds.ContentSequence =
  Sequence([content_item])` where `content_item.ValueType = "TEXT"` and
  `content_item.TextValue = MOCK_REPORT_TEXT`.
- `services/gateway/app/routers/studies.py::download_anonymised` — The
  `/studies/<alias_id>/anonymised` endpoint streams a ZIP of all anonymised
  DICOM files (not a single file). Fetch → extract first entry → parse.
- `packages/shared/shared/event_publisher.py::publish_study_status` — The
  webhook payload shape the pacs-simulator already receives at `/api/webhook`.
  Payload includes both `study_instance_uid` AND `alias_id` on every call,
  which is the basis for the local alias map.

### Webhook Coverage Audit (AI routing branch)

| StudyStatus            | Webhook emitted? | Source                           |
|------------------------|------------------|----------------------------------|
| `receiving`            | Yes              | `dicom_scp/handler.py`           |
| `received`             | Yes              | `dicom_scp/handler.py`           |
| `anonymising`          | Yes              | `anon_engine/main.py`            |
| `anonymised`           | Yes              | `anon_engine/main.py`            |
| `forwarding`           | **No** (DB only) | `forward_engine/main.py`         |
| `forwarded`            | **No** (DB only) | `forward_engine/main.py`         |
| `ai_result_received`   | **No** (DB only) | `dicom_scp/handler.py`           |
| `ai_result_available`  | **No** (DB only) | `result_engine/result_ingest.py` |
| `ai_result_delivered`  | **No** (DB only) | `result_engine/result_ingest.py` |
| `ai_completed`         | Yes              | `result_engine/main.py`          |

The plan derives the AI checkpoint from signals the pacs-simulator already has
(see Key Technical Decisions). Adding webhook emissions for the intermediate
states is explicitly out of scope.

### Institutional Learnings

- The `ZIP batch upload atomic insertion` fix (plan 2026-04-08-001) means
  header parsing happens outside the `_lock`, then all inserts happen inside
  one lock acquisition. Preserve that pattern when extending the metadata
  cache in Unit 1.
- `ai-vendor / restore_engine` style separated worker / HTTP concerns with
  module-level state is a proven pattern in this repo.

### External References

Not applicable — all patterns exist locally.

## Key Technical Decisions

- **AI checkpoint derivation without backend changes.** Scope bars platform
  webhook additions. The four checkpoints are derived as follows:
  - **Sent**: spinner on `receiving` SSE, ✓ on `received` SSE.
  - **Anon**: spinner on `anonymising` SSE, ✓ on `anonymised` SSE.
  - **AI**: spinner on `anonymised` SSE (AI work is downstream from here), ✓
    when either `ai_completed` SSE arrives *or* the pacs-simulator's own SCP
    receives an SR matching the study's UID (`result_received` local event) —
    whichever comes first.
  - **Result**: ✓ the moment the pacs-simulator SCP receives an SR matching
    the study's UID.
  This keeps the worklist truthful using signals the pacs-simulator already
  has. An optional fallback poll of `/api/studies` every 10s reconciles state
  if an SSE event is dropped (see Open Questions).
- **Worklist key = Study Instance UID** (not alias_id). The pacs-simulator
  knows the StudyInstanceUID on upload (from the DICOM file). The `alias_id`
  is learned later from the first webhook that carries both values. The
  worklist row is created immediately on upload; alias_id populates in when
  the first `anonymising`/`anonymised` webhook arrives.
- **Header cache lives in a new `worklist` module**, not in `queue.py`.
  `queue.py` stays focused on send lifecycle; `worklist.py` owns the unified
  state (headers, alias map, checkpoint flags, SR text). This keeps each
  module under ~200 LOC and single-purpose.
- **SR text parsing in the SCP handler** — `handle_store` already holds the
  full Dataset; extract `ContentSequence[0].TextValue` with defensive guards.
  Pass the extracted text through the existing entry dict and
  `result_received` SSE payload. No new message path.
- **Anonymisation diff fetched server-side**, not in the browser. New
  `/api/worklist/<study_uid>/anonymised-headers` endpoint downloads the ZIP
  via the existing `_proxy_stream` helper, opens it with `zipfile`, parses
  the first `.dcm` entry with `pydicom.dcmread(stop_before_pixels=True)`, and
  returns the tag values as JSON. No browser-side DICOM parsing. Cached
  in-memory on the pacs-simulator per study_uid for the session.
- **Side-effect note on the gateway `/anonymised` download**: the gateway
  conditionally flips status to `delivered` via BackgroundTask. For
  AI-routed studies the conditional update matches zero rows (status is
  already beyond `anonymised`), so it is a no-op. No defensive change
  required; document the behavior.
- **Accordion over modal** for the row detail, matching origin R10. Max one
  open row at a time.
- **Reset demo is local only**: clears the pacs-simulator in-process caches
  (worklist map, received-SR store, SSE client list stays). Does not touch
  platform state.
- **Single static file** (`index.html`). No build step, matches the current
  pacs-simulator pattern. Plain `fetch()` and `EventSource`.

## Open Questions

### Resolved During Planning

- **Q (origin): Which SSE events does the pacs-simulator currently receive
  for the AI routing branch?** Resolved: only `anonymised` and `ai_completed`
  for relevant states; intermediate states are DB-only. Derivation strategy
  above uses what is available.
- **Q (origin): Shape of `/api/studies/<id>/anonymised` response.**
  Resolved: it is a streaming ZIP of all anonymised files. Server-side unzip
  + first-entry parse is the right approach.
- **Q (origin): Where does header parsing happen on upload?** Resolved:
  extends the existing out-of-lock parse pattern in `add_study_files_batch`
  / `add_study_file` (queue.py). The new `worklist.record_upload(...)` is
  called from the same flow, using the already-parsed dataset.
- **Q (origin): SR ContentSequence extraction shape.** Resolved: parse
  `ds.ContentSequence[*]` items where `ValueType == "TEXT"` and concatenate
  `TextValue` with newline joiner; fall back to a safe placeholder string on
  any exception. Keeps the parser small and resilient to future SR variants.
- **Q (origin): Reset demo scope.** Resolved: clears pacs-simulator local
  state only (worklist map, received-SR store). Does not call the gateway.

### Deferred to Implementation

- Whether to add a periodic `/api/studies` sync as a robustness fallback, or
  rely entirely on SSE. Decision depends on whether demo rehearsals reveal
  any dropped events; default = SSE-only.
- Exact set of DICOM tags the Anonymisation Proof table shows. Requirements
  names 15 tags; final list will be tuned during frontend work to fit the
  demo screen width without horizontal scroll.
- Whether `+ Send Study` opens an inline collapsible panel above the
  worklist or a centered modal. Inline is simpler; modal gives more
  screen real estate for the drop zone. Decision at implementation time.

## High-Level Technical Design

> *This illustrates the intended approach and is directional guidance for review, not implementation specification. The implementing agent should treat it as context, not code to reproduce.*

Module and data-flow shape for the pacs-simulator:

```text
          ┌──────────────────────────────────────────────────────────┐
          │                  browser (single-page)                   │
          │   GET /api/worklist                                      │
          │   EventSource /api/events                                │
          │   GET /api/worklist/{uid}/anonymised-headers (lazy)      │
          │   GET /api/studies/{alias_id}/anonymised (download)      │
          │   POST /api/worklist/reset                               │
          └──────────────────────────────────────────────────────────┘
                          │                        ▲
                          ▼                        │ SSE
          ┌──────────────────────────────────────────────────────────┐
          │                  pacs-simulator (Flask)                  │
          │                                                          │
          │   main.py ── routes ── worklist.py ── events.broadcast   │
          │      │                    │                              │
          │      │                    ├─ upload → record_upload()    │
          │      │                    ├─ webhook → apply_webhook()   │
          │      │                    └─ scp SR → apply_result()     │
          │      │                                                   │
          │   queue.py (send worker)    scp.py (SR SCP receiver)     │
          │                             parses SR TextValue          │
          └──────────────────────────────────────────────────────────┘
                          │                        ▲ C-STORE SR
                          ▼ C-STORE study          │
                     dicom-scp ───────────▶ anon_engine ───▶ forward_engine
                                                                │
                                                                ▼
                                                   ai-vendor-simulator
                                                                │
                                                                ▼ C-STORE SR
                                                           dicom-scp  ───▶ result_engine
                                                                                │
                                                                                └─ C-STORE to pacs-sim:11113
```

Worklist row state machine:

```text
  upload                                    ai_completed OR SR arrived
    │                                                     │
    ▼                                                     ▼
  created ─► sent ─► anonymising ─► anonymised ─► AI ... ─► result
  (metadata   (receiving  (anonymising    (anonymised    (spinner)    (SR text
   cached,     → received  → anonymised    SSE learns     (result_received
   no alias)   SSE)         SSE)            alias_id)      local event)
```

## Implementation Units

- [x] **Unit 1: Worklist state module and header cache on upload**

**Goal:** Introduce `worklist.py` as the single source of truth for the
unified worklist (per-study cached headers, alias map, checkpoint state,
received SR text). Extend the upload path in `queue.py` to populate it.

**Requirements:** R5, R6, R7.

**Dependencies:** None.

**Files:**
- Create: `services/pacs_simulator/app/worklist.py`
- Modify: `services/pacs_simulator/app/queue.py` (add a
  `worklist.record_upload(...)` call in `add_study_file` and
  `add_study_files_batch`, reusing the already-parsed dataset)
- Test: `services/pacs_simulator/tests/test_worklist.py`

**Approach:**
- Module-level in-process `dict[study_uid, WorklistEntry]` guarded by a
  threading.Lock, matching the pattern in `queue.py` and `scp.py`.
- `record_upload(study_uid, filename, data)` parses the full tag set
  (PatientName, PatientID, PatientBirthDate, PatientSex, AccessionNumber,
  StudyDate, StudyTime, StudyDescription, StudyInstanceUID,
  SeriesInstanceUID, SOPInstanceUID, InstitutionName,
  ReferringPhysicianName, OperatorsName, StationName, Modality) using
  `pydicom.dcmread(BytesIO(data), stop_before_pixels=True)`. Missing tags
  become `None`. Stores under `study_uid`; idempotent on repeat files of
  the same study (merges file count, does not overwrite headers).
- `apply_webhook(payload)` updates checkpoint flags based on
  `payload["status"]` and learns `alias_id` the first time the payload has
  both. Emits a `worklist_update` SSE payload via `events.broadcast` with
  the updated entry snapshot.
- `apply_result(study_uid, sr_entry)` marks the `Result` checkpoint ✓,
  stores the SR text / source AE / timestamp. Called from `scp.py`.
- `snapshot()` returns a list of entry dicts (headers, alias_id,
  checkpoints, result_text, updated_at) for `GET /api/worklist`.
- `reset()` clears the dict (called by `POST /api/worklist/reset`).
- Header parsing happens outside the lock (matches queue.py); assignment
  happens inside.

**Patterns to follow:**
- `services/pacs_simulator/app/queue.py::_parse_dicom_header` for
  defensive header reading.
- `services/pacs_simulator/app/scp.py` for module-level state + lock
  + broadcast pattern.

**Test scenarios:**
- Happy path: `record_upload` with a CT DICOM sets all expected tags;
  `snapshot()` returns one row with the expected shape.
- Edge case: upload with missing `PatientName` / `AccessionNumber` /
  `StudyDate` → entry still created; missing fields are `None`.
- Edge case: second file for the same `StudyInstanceUID` → same row,
  `files_received` increments, headers not re-parsed.
- Edge case: DICOM bytes that `pydicom` cannot read → row created with
  fallback `study_uid` (`file:<filename>`) and all PHI tags `None`; no
  exception escapes.
- Error path: `apply_webhook` called with missing required fields →
  no-op, logs a warning, no exception.
- Happy path: two successive `apply_webhook` calls for a study whose
  alias_id appears for the first time in the second call — entry learns
  the alias on the second call.
- Integration: `apply_webhook({status: "received"})` → snapshot shows
  Sent ✓. Then `apply_webhook({status: "anonymised"})` → Anon ✓, AI
  spinner. Then `apply_result(...)` → AI ✓, Result ✓.
- Integration: `reset()` clears all rows; subsequent `snapshot()` is empty.

**Verification:**
- `uv run pytest services/pacs_simulator/tests/test_worklist.py -v` passes.
- Uploading one DICOM via `/api/send` produces a visible row via `GET
  /api/worklist` with all parsed headers populated.

---

- [x] **Unit 2: SCP handler parses SR TextValue and links to worklist**

**Goal:** Extend the pacs-sim SCP's `handle_store` to extract the Basic Text
SR report text from `ContentSequence` and register the result with the
worklist module, matching by `StudyInstanceUID`.

**Requirements:** R8 (Result checkpoint), R15, R16.

**Dependencies:** Unit 1.

**Files:**
- Modify: `services/pacs_simulator/app/scp.py` (extend `handle_store`)
- Modify: `services/pacs_simulator/tests/test_scp.py` (add SR-parse tests)

**Approach:**
- In `handle_store`, in addition to capturing SOPInstanceUID / SOPClassUID,
  capture `StudyInstanceUID` from the dataset.
- If the dataset has `ContentSequence`, iterate once and collect every item
  where `ValueType == "TEXT"`; join their `TextValue` fields with `\n`.
  On any exception, fall back to `None` (never crash the SCP).
- Build the entry dict with existing keys plus
  `study_uid` and `report_text` / `sr_generated_at` / `source_ae`.
- Call `worklist.apply_result(study_uid, entry)` so the worklist marks
  Result ✓ and stores the text.
- Keep the existing `_results` list + `result_received` SSE broadcast (for
  backward compatibility with any existing `/api/results` consumers during
  the transition).

**Patterns to follow:**
- Existing `handle_store` shape — guard every `getattr` and external call
  with try/except that returns `0x0000` regardless of internal parsing
  errors (C-STORE success must not depend on UI bookkeeping).

**Test scenarios:**
- Happy path: a mock DCM_STORE event with a Basic Text SR dataset carrying
  `StudyInstanceUID` and `ContentSequence[0].TextValue = "Report text"` →
  entry contains `report_text == "Report text"`, `worklist.apply_result`
  called with the correct uid.
- Edge case: SR dataset with no `ContentSequence` → `report_text is None`;
  no exception; SCP still returns `0x0000`.
- Edge case: SR dataset with `ContentSequence` but no `TextValue` on any
  item → `report_text is None`.
- Edge case: SR dataset with multiple text items → concatenated with
  `\n` in document order.
- Error path: `worklist.apply_result` raises → SCP still returns
  `0x0000`; warning logged.
- Integration: SR arrives for a StudyInstanceUID not in the worklist → a
  new row is created lazily with minimal metadata + the report; checkpoints
  Sent/Anon/AI all marked ✓ to reflect that the platform got at least that
  far (origin R20).

**Verification:**
- `uv run pytest services/pacs_simulator/tests/test_scp.py -v` passes.
- End-to-end demo run produces a worklist row where the Result column shows
  ✓ and the AI Report section shows the AI vendor's mock text.

---

- [x] **Unit 3: New worklist HTTP endpoints + SSE integration**

**Goal:** Expose the new worklist data shape via `/api/worklist`,
`/api/worklist/<study_uid>/anonymised-headers`, and
`POST /api/worklist/reset`. Wire `/api/webhook` and `/api/send` to push
updates into the worklist module.

**Requirements:** R3, R17, R18 (SSE updates).

**Dependencies:** Units 1 and 2.

**Files:**
- Modify: `services/pacs_simulator/app/main.py` (add routes, wire
  webhook → `worklist.apply_webhook`, wire `/api/send` to call
  `worklist.record_upload` for each file)
- Test: `services/pacs_simulator/tests/test_worklist_routes.py`

**Approach:**
- `GET /api/worklist` returns `{ "studies": worklist.snapshot() }`.
- `GET /api/worklist/<study_uid>/anonymised-headers`:
  1. Look up `alias_id` from `worklist.snapshot()` for `study_uid`. If
     missing or study not yet anonymised, return 404 with a clear error
     code (e.g. `anonymised_not_ready`).
  2. Fetch ZIP via existing `_proxy_stream("/studies/<alias>/anonymised")`.
  3. Open with `zipfile.ZipFile(BytesIO(bytes))`, pick the first entry
     whose name ends with `.dcm` (or the first entry at all if none match).
  4. `pydicom.dcmread(..., stop_before_pixels=True)` and extract the same
     tag set used in Unit 1 (for a clean 1:1 table).
  5. Return `{ "tags": [{"name": ..., "anonymised_value": ...}, ...] }`.
  6. Cache per `study_uid` in a module-level dict guarded by a lock; on
     subsequent calls return the cached shape without re-fetching.
- `POST /api/worklist/reset` → calls `worklist.reset()` and clears the
  per-study anonymised-tag cache; returns `{"ok": true}`.
- `POST /api/webhook` additionally calls `worklist.apply_webhook(payload)`
  after the existing broadcast so SSE clients and the worklist map stay
  in sync.
- `POST /api/send` additionally calls `worklist.record_upload(...)` for
  each uploaded file (zip-expanded entries included), inside the same
  loop that currently calls `queue.add_study_file` /
  `add_study_files_batch`.

**Patterns to follow:**
- `_proxy_stream` return convention (`(bytes, headers)` or a ready-made
  `Response` on error).
- Flask route shape used throughout `main.py`.

**Test scenarios:**
- Happy path: after `record_upload(...)` for one study, `GET /api/worklist`
  returns a list containing that study.
- Happy path: `POST /api/webhook` with a full payload →
  `worklist.apply_webhook` is invoked; the subsequent `GET /api/worklist`
  reflects the new checkpoint state.
- Happy path: `POST /api/worklist/reset` → worklist is empty on the next
  GET; anonymised-headers cache is empty.
- Edge case: `GET /api/worklist/<uid>/anonymised-headers` before an
  `alias_id` is known → 404 with `anonymised_not_ready`.
- Edge case: ZIP with no `.dcm` extension entry → fall back to the first
  entry; return parsed tags. If no entries at all, return 502 with
  `anonymised_zip_empty`.
- Error path: gateway returns 401 once then succeeds → existing retry
  logic in `_proxy_stream` covers it; the endpoint still returns 200.
- Error path: gateway returns 500 → endpoint propagates the 5xx with the
  existing error envelope.
- Integration: full pipeline — upload, wait for webhook sequence, SR
  arrival — end-to-end a single `GET /api/worklist` returns a row with
  all four checkpoints ✓ and a non-empty `report_text`.

**Verification:**
- `uv run pytest services/pacs_simulator/tests/test_worklist_routes.py
  -v` passes.
- Manual end-to-end run (see success criteria in origin) is reproducible.

---

- [x] **Unit 4: Frontend — worklist layout, toolbar, live updates**

**Goal:** Replace the four-panel UI in `index.html` with a single worklist
page: sticky toolbar, table with 10 columns, empty state, live updates
driven by SSE.

**Requirements:** R1–R9, R18–R20.

**Dependencies:** Unit 3.

**Files:**
- Modify: `services/pacs_simulator/app/static/index.html`
- Test: `services/pacs_simulator/tests/test_index_html.py` (light
  smoke tests — HTML contains the expected toolbar buttons / table
  headers / empty state copy; no jest introduced for a single static page)

**Approach:**
- Reuse the existing CSS variables / dark-theme design tokens from the
  current `index.html` so it feels cohesive with the ai-vendor UI.
- Toolbar is a flex row: `+ Send Study`, `Refresh`, `Reset demo`,
  spacer, study count.
- Table with 10 columns. Each row has `data-study-uid="…"` so SSE
  handlers can target it.
- Four checkpoint cells render one of three states: `empty` (–),
  `pending` (spinning dot), `done` (✓). A fourth `failed` state (✗, red)
  for `forwarding_failed`.
- Initial load: `GET /api/worklist` then render all rows.
- Live updates: SSE listener already exists; add handlers for
  `worklist_update` (update or insert a row) and keep existing handlers
  working for `queue_update` / `study_status` / `result_received` so the
  page works even if webhook ordering is unusual.
- `+ Send Study` toggles an inline collapsible panel above the table
  containing the existing drop-zone / Browse / Browse Folder affordances
  (from 2026-04-15-001 work). Once files are queued it auto-collapses.
- `Refresh` re-fetches `/api/worklist`. `Reset demo` POSTs
  `/api/worklist/reset` and then re-fetches.
- Graceful failure: fetch errors render an unobtrusive banner; row errors
  (e.g. failed anonymisation) show a red status dot but do not remove the
  row.

**Patterns to follow:**
- Existing SSE pattern in current `index.html` (EventSource + named
  listeners).
- Existing CSS tokens (`--bg-card`, `--indigo`, `--violet`, etc.).

**Test scenarios:**
- Happy path (smoke): page source contains the toolbar button IDs
  (`btn-send-study`, `btn-refresh`, `btn-reset-demo`), the table header
  cells with the expected labels, and the empty-state copy.
- Happy path (smoke): inline drop zone markup (`drop-wrapper`,
  `browse-files-btn`) still exists so the 2026-04-15-001 fixes continue
  to apply.

**Verification:**
- Visual inspection of the page in Chrome / Firefox / Safari at demo
  resolution shows a clean worklist.
- End-to-end demo run: clicking `+ Send Study`, dropping a multi-file
  study, watching a row appear and progress through Sent / Anon / AI /
  Result ticks within ≤ 20 s.

---

- [x] **Unit 5: Frontend — row detail accordion (three sections)**

**Goal:** Add the clickable row detail accordion with Study info,
Anonymisation Proof, and AI Report sections.

**Requirements:** R10–R17.

**Dependencies:** Unit 4.

**Files:**
- Modify: `services/pacs_simulator/app/static/index.html`

**Approach:**
- Clicking a row toggles a `<tr>` detail row directly beneath it (single
  detail open at a time).
- Three stacked sections (not tabs) for simplicity and demo readability:
  1. **Study info** — renders the cached headers from `/api/worklist` plus
     alias_id (muted) + upload timestamp.
  2. **Anonymisation Proof** — two-column table (Original / Anonymised).
     Left values from the cached worklist entry. Right values fetched lazily
     on first open via `GET /api/worklist/<uid>/anonymised-headers`;
     cached in the row DOM so it does not re-fetch on second open.
     Empty / removed values: strike-through left, red `— removed` on right.
     UIDs that differ: both sides shown, blue `changed` marker on right.
     Loading state: spinner + "Fetching anonymised DICOM…".
     Error state: inline retry button.
  3. **AI Report** — monospace block of `report_text`; "Awaiting AI
     report…" placeholder when the Result checkpoint is not yet ✓.
- Detail panel footer has one action: `Download anonymised DICOM` (hits
  `/api/studies/<alias_id>/anonymised`). Button is disabled with a
  tooltip when `alias_id` is not yet known.

**Patterns to follow:**
- Existing inline CSS pattern in `index.html`.
- `fetch()` + error-to-inline-banner pattern already used elsewhere.

**Test scenarios:**
- Happy path (smoke): the JS function that fetches anonymised-headers
  caches by `study_uid` (inspect the generated DOM attribute on second
  click — no extra network call should be issued).
- Visual: at least PatientName, PatientID, AccessionNumber, and
  ReferringPhysicianName appear in the Original column and are clearly
  marked as removed in the Anonymised column for a typical anonymised
  CT study.
- Visual: AI Report shows "No significant findings detected. Analysis
  generated by demo AI vendor." when the SR arrives.

**Verification:**
- End-to-end demo run: clicking a row and walking through Study info →
  Anonymisation Proof → AI Report tells the full story without
  navigation; the presenter can narrate each section in < 60 s.

---

- [x] **Unit 6: Retire superseded endpoints and reconcile tests**

**Goal:** Remove routes that the new worklist supersedes, remove dead
CSS / HTML from the old four-panel layout, and keep the test suite green.

**Requirements:** Hygiene; does not advance a numbered requirement but
prevents UI drift.

**Dependencies:** Units 1–5.

**Files:**
- Modify: `services/pacs_simulator/app/main.py` (remove `/api/queue`,
  `/api/results`, `/api/studies` proxy if unused, `/api/config/auto-send`
  if unused)
- Modify: `services/pacs_simulator/app/static/index.html` (remove any
  leftover CSS / HTML for the four old panels)
- Modify: `services/pacs_simulator/tests/test_main.py` (delete tests
  for removed routes; keep tests for `/api/worklist`, `/api/send`,
  `/api/webhook`, `/api/events`, `/api/studies/<id>/anonymised`)

**Approach:**
- Audit route usage in the new `index.html` before deleting anything.
  Keep any route the new UI still hits (notably the download-anonymised
  action still uses `/api/studies/<alias_id>/anonymised`).
- Prefer *removing* rather than keeping dead code (see CLAUDE.md —
  "Avoid backwards-compatibility hacks").

**Test scenarios:**
- `uv run pytest services/pacs_simulator -v` passes with no skipped
  worklist-related tests.

**Verification:**
- No dead routes linger; no orphaned CSS / HTML in the static file.
- Tests green locally and in CI.

## System-Wide Impact

- **Interaction graph:** The pacs-simulator `/api/webhook` endpoint is the
  single entry point for all backend status events. `worklist.apply_webhook`
  becomes a sibling of `events.broadcast` on this path; ordering matters —
  broadcast first (so SSE clients see the raw event), then apply to the
  worklist (so the next `/api/worklist` call is up to date).
- **Error propagation:** All new worklist code must treat missing tags /
  parse errors as `None` rather than exceptions. The SCP must still return
  `0x0000` on C-STORE regardless of downstream UI bookkeeping errors (see
  Unit 2).
- **State lifecycle risks:**
  - Worklist map grows unbounded unless trimmed. Apply the existing
    `_trim_history` style cap (e.g. 100 most-recent by updated_at).
  - Anonymised-headers cache grows unbounded across demo runs. Reset on
    `POST /api/worklist/reset` and bound to N entries (e.g. 50).
  - Race: `/api/worklist/<uid>/anonymised-headers` fetched before the
    webhook has taught the worklist the alias — returns 404 with a clear
    code; frontend retries on the next SSE update.
- **API surface parity:** None — the PACS Simulator is a demo service on
  the frontend / backend networks; no downstream code depends on its HTTP
  contracts beyond the browser SPA living in the same container.
- **Integration coverage:** Unit tests cannot prove the chain
  `anonymised SSE → AI spinner → SR arrival → Result ✓`. Verify by running
  the full docker-compose stack and sending a real study.
- **Unchanged invariants:**
  - Gateway `/studies` list response shape — no PHI added.
  - `study_instance_uid` never persisted or returned by the audit log or
    gateway — unchanged; local caching inside pacs-simulator is a
    boundary-safe action.
  - `publish_study_status` payload shape — unchanged.
  - Existing SCP C-STORE acceptance behavior — unchanged.

## Risks & Dependencies

| Risk | Mitigation |
|------|------------|
| Dropped webhook → worklist stuck with AI spinner forever | SR arrival also marks AI ✓; SR delivery is independent of the webhook transport. Optional `/api/studies` poll deferred (see Open Questions). |
| `/anonymised` ZIP fetch latency (multi-file CT can be tens of MB) | Fetch only on first open of Anonymisation Proof; cache result per study; show loading spinner. |
| Gateway background task flips status to `delivered` when pacs-sim fetches the anonymised ZIP | Conditional UPDATE matches zero rows for AI-routed studies (status already past `anonymised`). Documented; no code change. |
| In-process caches leak across demos | `Reset demo` button + bounded maps (Unit 6 / System-Wide Impact). |
| Future SR variants (Enhanced SR / Comprehensive SR) break TextValue extraction | Parser concatenates all `ValueType == "TEXT"` items defensively and falls back to `None` on any exception. No crash on unknown shapes. |
| Worklist row created without ever seeing the upload (SR arrives for a study the pacs-sim never sent) | Origin R20 + Unit 2 integration scenario — the SCP lazily creates a minimal row rather than dropping the SR. |

## Documentation / Operational Notes

- Update `services/pacs_simulator/README.md` (if present) or add a short
  comment at the top of `main.py` describing the worklist model and the
  four checkpoints.
- `docs/brainstorms/2026-04-14-002-lumus-demo-strategy-requirements.md`
  R13–R14 still apply — the Lumus demo specifically suggests not showing
  the PACS Simulator UI. This plan does not contradict that advice; the
  improved UI is for internal demos and non-Lumus audiences. No strategy
  doc edit required.
- No env var, docker-compose, or infra changes. Ports, networks, and
  AE titles are unchanged.

## Sources & References

- **Origin document:** [docs/brainstorms/2026-04-15-007-pacs-sim-worklist-demo-ui-requirements.md](../brainstorms/2026-04-15-007-pacs-sim-worklist-demo-ui-requirements.md)
- **Related prior plans:**
  - [docs/plans/2026-04-14-004-feat-demo-ai-vendor-simulator-plan.md](./2026-04-14-004-feat-demo-ai-vendor-simulator-plan.md) — built the AI vendor + SR delivery pipeline this plan presents.
  - [docs/plans/2026-04-15-001-feat-pacs-sim-upload-fix-ai-vendor-ui-plan.md](./2026-04-15-001-feat-pacs-sim-upload-fix-ai-vendor-ui-plan.md) — upload bug fixes this plan preserves.
  - [docs/plans/2026-04-14-001-feat-destination-config-result-delivery-plan.md](./2026-04-14-001-feat-destination-config-result-delivery-plan.md) — underlying result delivery pipeline.
- **Related code:**
  - `services/pacs_simulator/app/main.py`
  - `services/pacs_simulator/app/queue.py`
  - `services/pacs_simulator/app/scp.py`
  - `services/pacs_simulator/app/events.py`
  - `services/pacs_simulator/app/static/index.html`
  - `services/ai_vendor_simulator/ai_vendor_simulator/main.py::_build_sr`
  - `services/gateway/app/routers/studies.py::download_anonymised`
  - `packages/shared/shared/event_publisher.py::publish_study_status`
  - `packages/shared/shared/study_status.py::StudyStatus`
