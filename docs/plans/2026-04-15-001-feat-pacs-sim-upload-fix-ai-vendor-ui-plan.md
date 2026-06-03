---
title: "feat: Fix PACS simulator upload + add AI vendor status UI"
type: feat
status: completed
date: 2026-04-15
origin: docs/brainstorms/2026-04-15-006-pacs-sim-upload-fix-and-ai-vendor-ui-requirements.md
---

# feat: Fix PACS simulator upload + add AI vendor status UI

## Overview

Two demo blockers in the simulator layer. The PACS simulator's file upload panel is broken
(button unclickable, drag causes browser navigation). The AI vendor simulator has no web UI,
so during a demo it is a black box — the presenter cannot show the audience that a study
was received and processed.

This plan fixes both upload bugs with targeted CSS/JS changes and adds a lightweight Flask
status page to the AI vendor simulator, mirroring the established pacs-simulator pattern.

## Problem Frame

- **Upload bugs**: The `.drop-wrapper::before` pseudo-element covers the "Browse Files"
  button with `pointer-events` intercepting clicks. Drag-and-drop only prevents browser
  navigation inside `#drop-zone`; dragging to any other page area triggers browser default
  (navigate to dropped file).
- **No AI vendor UI**: The service is a pure Python `__main__` script with no HTTP server.
  A demo presenter watching the pipeline has no visibility into what the AI vendor received
  or sent.

## Requirements Trace

- R1. Clicking "Browse Files" opens the OS file picker and files are sent to `/api/send`.
- R2. Dragging files anywhere on the page does not cause browser navigation.
- R3. Dropping onto the drop zone uploads correctly; dropping elsewhere is silently suppressed.
- R4. The drag-over visual state remains stable when the cursor moves over child elements.
- R5. The AI vendor exposes a web UI at a configurable HTTP port (default 3003).
- R6. Each processed study entry shows: truncated Study UID, file count, status, timestamp.
- R7. Status updates without page refresh (polling every 3 seconds).
- R8. Dark theme consistent with the PACS simulator UI.
- R9. HTTP server does not interfere with the DICOM SCP (separate thread/port).
- R10. HTTP port is configurable via env var, documented in `.env.example`.

## Scope Boundaries

- No change to pacs-simulator backend routes or queue logic.
- No change to ai-vendor DICOM SCP logic (handler functions are unchanged).
- AI vendor study list is in-memory only — cleared on restart.
- No DICOM viewer or file download in the AI vendor UI.
- No authentication on the AI vendor UI.

## Context & Research

### Relevant Code and Patterns

- **pacs-simulator Flask app factory** — `services/pacs_simulator/app/main.py`: `create_app()` returns a `Flask` instance; Gunicorn `--workers 1 --threads 4` drives it; same process holds all shared in-memory state.
- **SCP-alongside-WSGI pattern** — `services/pacs_simulator/app/scp.py`: SCP starts at module import time via `ae.start_server(..., block=False)` when `PACS_SCP_AUTOSTART=1`; test suites set `PACS_SCP_AUTOSTART=0` before importing.
- **SSE fan-out** — `services/pacs_simulator/app/events.py` and `main.py`: SSE via `Response(stream_with_context(...), content_type="text/event-stream")` with a `threading.Lock`-protected `queue.Queue` list.
- **pacs-simulator UI** — `services/pacs_simulator/app/static/index.html`: dark theme (CSS variables `--bg-base`, `--indigo`, `--cyan`, etc.), card/panel layout, polling via `setInterval` fallback, SSE primary — mirrors this exactly for the AI vendor UI.
- **ai-vendor current entry point** — `services/ai_vendor_simulator/ai_vendor_simulator/main.py`: `main()` loop does `ae.start_server(block=False)` + `while not stop.is_set(): time.sleep(1)` + shutdown thread join. Gunicorn replaces this loop.
- **non-daemon thread exit behavior** — Non-daemon threads in `_active_threads` prevent the Python process from exiting. When Gunicorn delivers SIGTERM, workers receive it, but non-daemon threads hold the process until they complete naturally. No explicit `join()` is needed in the Gunicorn path; Python's default exit semantics handle it.
- **pacs-simulator Dockerfile** — `services/pacs_simulator/Dockerfile`: two-stage build with `uv sync --package pacs_simulator`; CMD uses `gunicorn app.main:app --bind 0.0.0.0:3002 --workers 1 --threads 4`.
- **ai-vendor Dockerfile** — `services/ai_vendor_simulator/Dockerfile`: identical two-stage build structure; currently CMD is `python -m ai_vendor_simulator.main`; needs Gunicorn CMD + EXPOSE update.

### Institutional Learnings

- Module-level SCP startup at import time is the established pattern in this repo. Guarding with `PACS_SCP_AUTOSTART` prevents port binding during test collection.
- Non-daemon threads (`_active_threads`) safely hold the process alive through Gunicorn SIGTERM — confirmed as the existing pattern for the pacs-simulator SCP threads.
- `pointer-events: none` is the correct CSS fix for decorative pseudo-elements; z-index changes alone do not suppress event interception.

## Key Technical Decisions

- **Polling (3 s) over SSE for AI vendor UI**: SSE adds threading complexity (Lock-protected client list, streaming response) that is not justified for a status list that changes slowly (one study every few seconds). Polling is simpler to implement, simpler to test, and adequate for demo use.
- **Module-level SCP autostart in ai-vendor**: Same guard pattern as pacs-simulator (`AI_VENDOR_SCP_AUTOSTART` env var). Gunicorn imports the Flask app module; SCP starts non-blocking inside that import. Tests set `AI_VENDOR_SCP_AUTOSTART=0`.
- **Gunicorn replaces the `while not stop.is_set()` main loop**: Gunicorn handles SIGTERM, worker lifecycle, and process exit. The explicit `stop` event and signal handlers in `main()` are no longer needed.
- **`_completed` list in `main.py` (shared module state)**: Same pattern as `_results` in `scp.py` — a Lock-protected module-level list. The Flask `app.py` imports `main` to read it. One process, `--workers 1`, so no cross-process state issues.
- **HTTP port 3003**: 3001 = dashboard, 3002 = pacs-simulator; 3003 is the natural next slot. Published as `127.0.0.1:3003:3003` in compose.
- **Cap `_completed` at 200 entries**: Prevents unbounded memory growth across a long demo session. Oldest entries are dropped when the cap is exceeded.
- **Document-level drag prevention**: Attaching `dragover`/`drop` preventDefault at the `document` level is the minimal fix. It does not affect the drop-zone-specific upload logic, which runs first (the drop zone handler still collects and uploads files).

## Open Questions

### Resolved During Planning

- **How does pacs-simulator run SCP alongside Flask?** Module-level autostart in `scp.py`, guarded by `PACS_SCP_AUTOSTART`. Gunicorn drives the Flask process; SCP starts non-blocking on the same worker's import. `--workers 1 --threads 4` keeps all shared state in one process.
- **SSE or polling for AI vendor UI?** Polling — simpler, adequate for the demo cadence (see Key Technical Decisions above).
- **`accept=".dcm"` relaxation?** Keep `.dcm` only; the filter is applied in JS (`f.name.toLowerCase().endsWith('.dcm')`) and the `accept` attribute is a hint. The bug is at the CSS/document-event level, not the file-type filter.

### Deferred to Implementation

- **Exact gunicorn CLI flags for ai-vendor**: Match pacs-simulator's `--workers 1 --threads 4 --timeout 120` — verify no flag interactions with the SCP thread during implementation.
- **`_completed` dict schema**: Decide exact field names (`study_uid`, `file_count`, `status`, `timestamp`, `modality`?) during implementation by mirroring what the status UI template actually needs.

## Implementation Units

- [x] **Unit 1: Fix PACS simulator upload bugs**

**Goal:** Make the "Browse Files" button clickable, prevent browser navigation on drag anywhere outside the drop zone, and stabilize the drag-over visual state.

**Requirements:** R1, R2, R3, R4

**Dependencies:** None

**Files:**
- Modify: `services/pacs_simulator/app/static/index.html`

**Approach:**
- Add `pointer-events: none;` to the `.drop-wrapper::before` CSS rule (line ~155). This unblocks all click events on child elements (buttons, inputs) that the transparent pseudo-element was intercepting.
- Add two document-level listeners immediately after the existing `dropZone` drag listeners: `document.addEventListener('dragover', e => e.preventDefault())` and `document.addEventListener('drop', e => e.preventDefault())`. These suppress browser navigation for drops outside the drop zone; the `#drop-zone`-specific drop handler still runs for in-zone drops because it has its own `e.preventDefault()`.
- Fix the `dragleave` false-fire: replace the bare `dragleave` handler with one that checks `!dropZone.contains(e.relatedTarget)` before removing the `drag-over` class, preventing flicker when the cursor moves over inner elements (icon, text, buttons).

**Patterns to follow:**
- `services/pacs_simulator/app/static/index.html` — existing CSS variable conventions, existing JS structure

**Test scenarios:**
- *Manual / browser verification* — no backend change, no unit test target. Verification is visual:
  - Click "Browse Files" → OS file picker opens
  - Drag `.dcm` file to page header area → no navigation or download; file is silently ignored
  - Drag `.dcm` file to the drop zone → glow activates, file is uploaded and queued
  - Drag from drop zone interior to button text → glow does not flicker off then back on

**Verification:**
- "Browse Files" button triggers OS file picker on Chrome and Firefox.
- Dropping a file outside the drop zone does not navigate or download.
- Drop zone still accepts and uploads `.dcm` files.

---

- [x] **Unit 2: Add completed-study state tracking to ai-vendor-simulator**

**Goal:** Record each processed study (UID, file count, status, timestamp) in a module-level list so the Flask layer can expose it.

**Requirements:** R6 (data availability for UI)

**Dependencies:** None

**Files:**
- Modify: `services/ai_vendor_simulator/ai_vendor_simulator/main.py`
- Test: `services/ai_vendor_simulator/tests/test_main.py`

**Approach:**
- Add `_completed: list[dict]` and `_completed_lock: threading.Lock` at module level alongside existing `_conn_datasets` and `_lock`.
- Add `get_completed() -> list[dict]` — returns a snapshot copy of `_completed` under the lock, same pattern as `scp.py`'s `get_results()`.
- In `_process_study()`: after `_send_sr()` succeeds, `_threads_lock`-guarded: append `{"study_uid": ..., "file_count": ..., "status": "sr_sent", "timestamp": ..., "modality": ...}` to `_completed`. On any exception: append with `"status": "send_failed"`.
- Cap `_completed` at 200 entries: when length exceeds 200 after append, `del _completed[200:]` (keeps newest first if entries are prepended, or oldest are dropped if appended — implement as append + cap; newest will be at the tail).
- Extract modality from the first dataset's `Modality` tag if present, else `"UNKNOWN"`.

**Patterns to follow:**
- `services/pacs_simulator/app/scp.py` — `_results` list, `threading.Lock`, `get_results()` snapshot copy, cap at `MAX_RESULTS`.

**Test scenarios:**
- *Happy path*: `_process_study` completes successfully → `get_completed()` returns one entry with `status = "sr_sent"`, matching `study_uid`, correct `file_count`.
- *Error path*: `_send_sr` raises an exception inside `_process_study` → entry appended with `status = "send_failed"`.
- *Cap enforcement*: Populate `_completed` with 201 entries → `get_completed()` returns exactly 200.
- *Snapshot isolation*: Mutating the list returned by `get_completed()` does not affect the internal `_completed` list.
- *Modality extraction*: Dataset has `Modality = "CT"` → entry carries `modality = "CT"`. Dataset lacks `Modality` tag → `modality = "UNKNOWN"`.

**Verification:**
- All existing `test_main.py` tests still pass.
- New tests pass for the five scenarios above.
- `get_completed()` is importable and callable from a separate module without side effects.

---

- [x] **Unit 3: Add Flask HTTP layer to ai-vendor-simulator**

**Goal:** Serve a status API (`GET /api/status`) and a root page (`GET /`) from the ai-vendor process. Restructure the entry point to use Gunicorn instead of the `while not stop.is_set()` loop, with the SCP starting non-blocking at module import time.

**Requirements:** R5, R9

**Dependencies:** Unit 2 (Unit 3 reads `get_completed()`)

**Files:**
- Create: `services/ai_vendor_simulator/ai_vendor_simulator/app.py`
- Modify: `services/ai_vendor_simulator/ai_vendor_simulator/config.py`
- Modify: `services/ai_vendor_simulator/ai_vendor_simulator/main.py`
- Modify: `services/ai_vendor_simulator/pyproject.toml`
- Test: `services/ai_vendor_simulator/tests/test_app.py` (new file)

**Approach:**
- `pyproject.toml`: add `flask>=3.0` and `gunicorn>=22.0` to `[project] dependencies`.
- `config.py`: add `HTTP_PORT: int = int(os.environ.get("HTTP_PORT", "3003"))` and `SCP_AUTOSTART: bool = os.environ.get("AI_VENDOR_SCP_AUTOSTART", "1") == "1"`.
- `main.py` restructure:
  - Move SCP startup (AE creation, handler registration, `ae.start_server(block=False)`) to a module-level `_start_scp()` function called at module import time when `config.SCP_AUTOSTART` is `True`. Store the returned server handle in a module-level `_server` variable.
  - Remove the `main()` function's `while not stop.is_set()` loop, the `stop` event, and the explicit signal handlers — Gunicorn owns those.
  - Keep `handle_store`, `handle_conn_close`, `_process_study`, `_send_sr`, `_build_sr`, `get_completed`, `_conn_datasets`, `_completed`, and all related locks.
- `app.py`:
  - Flask app factory `create_app()` that imports `main` (triggering SCP autostart on first import) and registers two routes:
    - `GET /api/status` — returns `jsonify({"studies": get_completed()})` (most-recent-first, truncated to 50 for the API response).
    - `GET /` — returns `send_from_directory("static", "index.html")`.
  - Module-level `app = create_app()` for Gunicorn.
- `test_app.py` uses `app.dependency_overrides`-style approach: monkeypatch `AI_VENDOR_SCP_AUTOSTART=0`, create app with `create_app()`, use `app.test_client()`.

**Patterns to follow:**
- `services/pacs_simulator/app/main.py` — `create_app()`, `send_from_directory`, route structure.
- `services/pacs_simulator/app/scp.py` — `PACS_SCP_AUTOSTART` guard at module level.

**Test scenarios:**
- *Happy path*: `GET /api/status` with empty `_completed` → `200`, `{"studies": []}`.
- *Happy path*: `GET /api/status` after monkeypatching `_completed` with one entry → `{"studies": [<entry>]}`.
- *Root page*: `GET /` → `200`, response body contains `<!doctype html` (case-insensitive).
- *Cap at API level*: Monkeypatch `_completed` with 100 entries → `GET /api/status` returns at most 50 entries.
- *AUTOSTART guard*: Import `main` with `AI_VENDOR_SCP_AUTOSTART=0` → no port binding occurs (no exception; `_server` is None).

**Verification:**
- `uv run pytest services/ai_vendor_simulator -v` passes all tests.
- `uv run flask --app ai_vendor_simulator.app:app run --port 3003` starts without error (manual local check during implementation).

---

- [x] **Unit 4: Build AI vendor status UI (static HTML)**

**Goal:** A dark-themed single-page status list that polls `/api/status` every 3 seconds and renders study processing history.

**Requirements:** R5, R6, R7, R8

**Dependencies:** Unit 3 (the Flask route must exist to serve the page and the API)

**Files:**
- Create: `services/ai_vendor_simulator/ai_vendor_simulator/static/index.html`

**Approach:**
- Single self-contained HTML file (no bundler, no external CDN). Inline CSS and JS, same as pacs-simulator's `index.html`.
- CSS variables matching pacs-simulator: `--bg-base`, `--bg-card`, `--text-primary`, `--text-muted`, `--text-secondary`, `--border`, `--indigo`, `--violet`, `--cyan` — exact same values for visual consistency.
- Layout: header with AI vendor name/branding, one card showing the study list. Each row: truncated Study UID (last 16 chars), modality badge, file count, status badge (color-coded: green for `sr_sent`, red for `send_failed`, yellow for in-progress), and timestamp.
- JS: `setInterval(loadStatus, 3000)` calls `fetch('/api/status')`, updates the list in place. Runs once on DOMContentLoaded.
- Status badge colors: `sr_sent` → green (`#10b981`), `send_failed` → red (`#fda4af`), `processing` → yellow (`#fbbf24`).
- Empty state: "No studies processed yet." in muted text.
- No external dependencies, no bundler.

**Patterns to follow:**
- `services/pacs_simulator/app/static/index.html` — CSS variables, card layout, JS polling pattern.

**Test scenarios:**
- *Visual / manual only* — no backend logic; verification is by loading the page in a browser.

**Verification:**
- `http://localhost:3003` loads and shows "No studies processed yet."
- After sending a study through the pipeline, the page updates within 3 seconds to show the study entry with correct status.
- Visual style matches the pacs-simulator (same dark background, same font, same card style).

---

- [x] **Unit 5: Docker Compose + .env.example wiring**

**Goal:** Publish the ai-vendor HTTP port to the host and configure Gunicorn as the entry point so the demo UI is accessible at `http://localhost:3003`.

**Requirements:** R10

**Dependencies:** Unit 3 (Gunicorn CMD requires the Flask app)

**Files:**
- Modify: `services/ai_vendor_simulator/Dockerfile`
- Modify: `docker-compose.yml`
- Modify: `.env.example`

**Approach:**
- `Dockerfile`:
  - Add `EXPOSE 3003` (alongside existing `EXPOSE 11115`).
  - Change CMD to `gunicorn ai_vendor_simulator.app:app --bind 0.0.0.0:3003 --workers 1 --threads 4 --timeout 120`. Gunicorn is available after Unit 3 adds it to pyproject.toml.
- `docker-compose.yml` ai-vendor-simulator block:
  - Add `ports: ["127.0.0.1:3003:3003"]` to restrict host binding to localhost (consistent with pacs-simulator's port binding approach).
  - Add `HTTP_PORT: ${AI_VENDOR_HTTP_PORT:-3003}` to the `environment:` block.
- `.env.example`:
  - Add `AI_VENDOR_HTTP_PORT=3003` with a comment in the existing "AI Vendor Simulator" section.
- After rebuilding (`make down && docker compose --profile pacs_simulator up --build -d`), `http://localhost:3003` must serve the status page.

**Patterns to follow:**
- `services/pacs_simulator/Dockerfile` — CMD with gunicorn flags.
- `docker-compose.yml` pacs-simulator block — port binding pattern.

**Test scenarios:**
- *No unit test* — Docker wiring is validated by container startup and manual HTTP access.
- *Compose validation*: `docker compose --profile pacs_simulator config` shows the `ports` entry for `ai-vendor-simulator`.

**Verification:**
- `docker compose --profile pacs_simulator up --build -d` completes without error.
- `curl -s http://localhost:3003/api/status` returns `{"studies": []}`.
- `curl -s http://localhost:3003/` returns an HTML page.

---

## System-Wide Impact

- **Interaction graph:** Only `services/pacs_simulator/app/static/index.html` and `services/ai_vendor_simulator/` are touched. No shared packages, no gateway, no dicom-scp changes.
- **Error propagation:** The Flask `/api/status` route reads a snapshot list — no database, no external call. Failure is limited to `500` if the import fails at startup.
- **State lifecycle risks:** `_completed` is in-memory only. It grows up to 200 entries and is cleared on container restart — expected and acceptable for a demo service.
- **API surface parity:** No agent-facing API is added. The status endpoint is browser-only and demo-only.
- **Integration coverage:** The SCP-alongside-Flask pattern is already proven in pacs-simulator. The main risk is the Gunicorn transition for ai-vendor: the existing `_active_threads` join-on-exit logic moves to Python's non-daemon thread semantics (process stays alive until threads finish), which is correct but different from the explicit `join()` in the old `main()`.
- **Unchanged invariants:** DICOM SCP handler logic (`handle_store`, `handle_conn_close`, `_process_study`, `_send_sr`, `_build_sr`) is not modified. The pacs-simulator backend routes and queue are not touched. The ai-vendor DICOM port (11115) and AE title are unchanged.

## Risks & Dependencies

| Risk | Mitigation |
|------|------------|
| `_active_threads` not joined on Gunicorn SIGTERM (in-flight SR sends are abandoned) | Non-daemon threads hold the process alive; Gunicorn's `--timeout 120` gives each worker 120 s to exit, which covers the max AI processing delay (3 s) + SR send. No explicit join needed. |
| Port 3003 conflicts with another service on the host | Published as `127.0.0.1:3003:3003` — only accessible locally. Check `lsof -i :3003` if startup fails. |
| `uv lock` changes after adding Flask + Gunicorn to pyproject.toml may touch shared packages | ai_vendor_simulator is an isolated workspace member. Lock update affects only its subtree. Run `uv lock` after adding dependencies and verify no unintended version pins change. |
| CSS/JS changes to pacs-simulator HTML could regress existing upload flow | The bug fixes are additive (adding `pointer-events: none`, adding two document listeners, tightening dragleave guard). No existing handler is modified. |

## Documentation / Operational Notes

- Add `AI_VENDOR_HTTP_PORT=3003` to `.env.example` AI Vendor Simulator section.
- Demo setup instruction: after `docker compose --profile pacs_simulator up`, open `http://localhost:3002` (PACS sim) and `http://localhost:3003` (AI vendor) side by side.
- No `make` target changes required — `make up` with the profile handles both.

## Sources & References

- **Origin document:** [docs/brainstorms/2026-04-15-006-pacs-sim-upload-fix-and-ai-vendor-ui-requirements.md](../brainstorms/2026-04-15-006-pacs-sim-upload-fix-and-ai-vendor-ui-requirements.md)
- pacs-simulator Flask app factory: `services/pacs_simulator/app/main.py`
- pacs-simulator SCP autostart pattern: `services/pacs_simulator/app/scp.py`
- pacs-simulator UI reference: `services/pacs_simulator/app/static/index.html`
- ai-vendor current main: `services/ai_vendor_simulator/ai_vendor_simulator/main.py`
- ai-vendor Dockerfile: `services/ai_vendor_simulator/Dockerfile`
