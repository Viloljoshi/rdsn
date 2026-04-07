---
title: "feat: PACS Simulator — Demo Client Application"
type: feat
status: completed
date: 2026-04-01
origin: docs/brainstorms/2026-04-01-pacs-simulator-requirements.md
---

# feat: PACS Simulator — Demo Client Application

## Overview

Build a self-contained Python web application that lets a presenter run the full DICOM anonymisation demo from a single browser tab. The app acts as both PACS sender (drag-and-drop C-STORE) and demo client (live studies panel, one-click Send Back restore trigger). It runs as an opt-in Docker container at `http://localhost:3002` and requires no configuration beyond `docker compose up pacs-simulator`.

## Problem Frame

Live demos currently require a presenter to type `storescu` CLI commands and paste JWT tokens into curl commands. This plan eliminates that friction by shipping a polished browser UI bundled with the platform. (see origin: `docs/brainstorms/2026-04-01-pacs-simulator-requirements.md`)

## Requirements Trace

| ID | Requirement | Unit |
|----|-------------|------|
| R1–R2 | Drag-and-drop zone; queued files dispatched via C-STORE to `DICOM_SCP:11112` | U2, U3 |
| R3–R4 | Per-file status rows (queued → sending → done/failed), real-time updates | U3, U4 |
| R5–R6 | Live studies list polling every 3–5s; alias ID, status badge, updated_at | U4, U5 |
| R7 | Status badge colours match admin dashboard (grey/blue/green/amber/purple) | U5 |
| R8 | Auto-refresh without page reload | U5 |
| R9–R10 | Download Anonymised / Download Restored buttons | U4, U5 |
| R11–R14 | Send Back → button: downloads anonymised, re-uploads via POST /restore, spinner state | U4, U5 |
| R15–R16 | Admin auto-login on startup; silent re-auth on token expiry | U1 |
| R17 | `profiles: [pacs_simulator]` — not started by default | U6 |
| R18 | Accessible at `http://localhost:3002` | U6 |
| R19 | REST proxied server-side; browser only talks to `pacs-simulator:3002` | U4 |
| R20 | `GATEWAY_URL` and `DICOM_SCP_HOST`/`DICOM_SCP_PORT` configurable via env vars | U1, U3 |

## High-Level Technical Design

*This illustrates the intended approach and is directional guidance for review, not implementation specification. The implementing agent should treat it as context, not code to reproduce.*

```
Browser (port 3002)
  │  POST /api/send           → Flask route → threading.Thread queue (pynetdicom C-STORE)
  │  GET  /api/queue          → Flask route → returns queue state (list of file statuses)
  │  GET  /api/studies        → Flask route → requests.get(GATEWAY_URL/studies)
  │  GET  /api/studies/{id}/anonymised  → Flask route → streams from gateway
  │  POST /api/studies/{id}/restore     → Flask route → downloads anon, re-uploads to gateway
  │  GET  /                   → Flask route → serves index.html
  │
Flask app (Gunicorn, port 3002)
  │
  ├─ auth.py — auto-login on startup, token stored in module-level var, re-auth on 401
  ├─ queue.py — threading.Thread loop; deque of {id, filename, status, error}
  └─ proxy.py — thin requests wrappers for gateway calls

Browser JS (index.html — single file, vanilla)
  ├─ Drag-and-drop zone → POST /api/send (FormData)
  ├─ setInterval(3s) → GET /api/queue → renders send queue rows
  └─ setInterval(4s) → GET /api/studies → renders studies panel + action buttons
```

**Key constraints carried forward from research:**
- pynetdicom `assoc.send_c_store()` is synchronous — the send loop runs in a `threading.Thread` (not asyncio), which is correct for Flask/Gunicorn threaded mode
- Flask `MAX_CONTENT_LENGTH` must be set to `600 * 1024 * 1024` (600 MB) for large DICOM files
- No SSE needed — `setInterval` polling at 3–4s is sufficient and simpler
- All gateway calls use `requests.Session` with a shared auth token; 401 response triggers `auth.reauthenticate()` then one retry

## Deferred to Implementation

- Exact Gunicorn worker/thread configuration (`--workers 1 --threads 4` is a reasonable starting point for demo load)
- Whether to use `uuid4()` for send-queue item IDs or a simple counter — either works; implementer's choice

## Implementation Units

### Unit 1 — Service scaffold and auth module

- **Goal**: Create the `services/pacs_simulator/` uv workspace member with pyproject.toml, Dockerfile, app package skeleton, and auto-auth module.
- **Requirements**: R15, R16, R20
- **Dependencies**: None
- **Files**:
  - `services/pacs_simulator/pyproject.toml` (create)
  - `services/pacs_simulator/Dockerfile` (create)
  - `services/pacs_simulator/app/__init__.py` (create — empty)
  - `services/pacs_simulator/app/auth.py` (create)
  - `services/pacs_simulator/app/config.py` (create)
- **Approach**:
  - `pyproject.toml`: `name = "pacs_simulator"`, Python `>=3.12`, dependencies: `flask`, `gunicorn`, `requests`, `pynetdicom`, `pydicom`. No root `pyproject.toml` change needed — `services/*` glob auto-includes it.
  - `Dockerfile`: Mirror the two-stage pattern from other Python services. Builder stage: `ghcr.io/astral-sh/uv:python3.12-bookworm-slim`; runtime: `python:3.12-slim-bookworm`, uid/gid 10001. Expose port 3002. CMD: `gunicorn app.main:app --bind 0.0.0.0:3002 --workers 1 --threads 4`.
  - `config.py`: Reads `GATEWAY_URL` (default `http://gateway:8000`), `DICOM_SCP_HOST` (default `dicom-scp`), `DICOM_SCP_PORT` (default `11112`), `ADMIN_USERNAME` (default `admin`), `ADMIN_PASSWORD` (required, no default).
  - `auth.py`: Module-level `_token: str | None`. `get_token()` returns current token, calling `authenticate()` if None. `authenticate()` posts to `{GATEWAY_URL}/auth/token` with `grant_type=password` form data. `reauthenticate()` clears token and re-calls `authenticate()`. Thread-safe via `threading.Lock`.
- **Test scenarios**:
  - `auth.get_token()` on cold start calls authenticate and stores token
  - `auth.authenticate()` raises on HTTP 401 (wrong credentials)
  - `auth.reauthenticate()` clears existing token before re-auth
  - `config.py` raises `ValueError` if `ADMIN_PASSWORD` is unset
- **Patterns to follow**: `services/auth/app/config.py` for settings pattern; `services/secure_ledger/Dockerfile` for two-stage build pattern

---

### Unit 2 — Send queue module

- **Goal**: Background thread that drains a deque of pending DICOM files, sending each via C-STORE and updating per-item status.
- **Requirements**: R2, R3, R4
- **Dependencies**: Unit 1 (auth module for `get_token` — not needed for C-STORE, but queue module reads config)
- **Files**:
  - `services/pacs_simulator/app/queue.py` (create)
- **Approach**:
  - `collections.deque` of item dicts: `{id, filename, data: bytes, status: "queued"|"sending"|"done"|"failed", error: str|None}`.
  - `add_file(filename, data)` appends to deque, returns item id.
  - `get_status()` returns list of all items (snapshot, newest first for display).
  - Background thread started once at module import time (daemon=True). Loop: pop leftmost item; set status=sending; call `_send_dicom(item)`; set status=done or failed.
  - `_send_dicom(item)`: use `pydicom.dcmread(io.BytesIO(item["data"]))` to parse, then `ae.associate(DICOM_SCP_HOST, DICOM_SCP_PORT, ae_title=DICOM_AE_TITLE)` and `assoc.send_c_store(dataset)`. Close association after each file.
  - `DICOM_AE_TITLE` read from config (default `DICOM_SCP`).
  - Keep last 50 completed items in memory for display; older items are discarded.
- **Test scenarios**:
  - `add_file()` sets initial status to `"queued"`
  - After thread processes an item, status transitions to `"done"` (use a mock `_send_dicom` or inject a fake sender)
  - Failed C-STORE sets status to `"failed"` and populates `error` field
  - `get_status()` returns newest items first
  - Queue drains sequentially (second file only starts after first finishes)
- **Patterns to follow**: No existing send-queue pattern in repo — use Python stdlib `threading.Thread` + `collections.deque`

---

### Unit 3 — Flask application and proxy routes

- **Goal**: Flask app factory with all API routes — file receive, queue status, and server-side gateway proxy.
- **Requirements**: R5, R6, R9, R10, R11–R14, R19, R20
- **Dependencies**: Unit 1 (auth), Unit 2 (queue)
- **Files**:
  - `services/pacs_simulator/app/main.py` (create)
- **Approach**:
  - `create_app()` factory. Set `MAX_CONTENT_LENGTH = 600 * 1024 * 1024`.
  - Routes:
    - `GET /` → serve `static/index.html`
    - `POST /api/send` → accept `multipart/form-data` file(s); for each file, call `queue.add_file(filename, data)`; return `{"queued": N}`.
    - `GET /api/queue` → return `queue.get_status()` as JSON.
    - `GET /api/studies` → `_proxy_get("/studies")` with optional `?page=` / `?limit=` passthrough.
    - `GET /api/studies/<alias_id>/anonymised` → `_proxy_stream("/studies/<alias_id>/anonymised")` — stream the binary response back with `Content-Disposition: attachment`.
    - `POST /api/studies/<alias_id>/restore` → `_send_back(alias_id)`: call `_proxy_stream("/studies/<alias_id>/anonymised")` to get bytes, then POST those bytes to `/studies/<alias_id>/restore` as `multipart/form-data` with field name `file`.
  - `_proxy_get(path)`: `requests.get(GATEWAY_URL + path, headers={"Authorization": f"Bearer {auth.get_token()}"})`. On 401: `auth.reauthenticate()`, retry once. Return JSON response.
  - `_proxy_stream(path)`: Same as above, but `stream=True`, return raw bytes.
  - All proxy errors return `{"error": str}` with appropriate HTTP status code.
  - `app = create_app()` at module bottom for Gunicorn entry point.
- **Test scenarios**:
  - `POST /api/send` with a valid `.dcm` file returns `{"queued": 1}` and adds to queue
  - `POST /api/send` with no file returns 400
  - `GET /api/studies` proxies to gateway and returns studies JSON
  - `GET /api/studies/{id}/anonymised` streams binary content
  - `POST /api/studies/{id}/restore` calls gateway download then re-upload
  - 401 from gateway triggers re-auth and retry — second call returns success
  - Gateway unreachable returns 502 with `{"error": ...}`
- **Patterns to follow**: `services/gateway/app/main.py` for Flask-like factory pattern; proxy pattern is unique to this service

---

### Unit 4 — Frontend: drag-and-drop and send queue UI

- **Goal**: Single-file HTML with drag-and-drop file upload zone and real-time send queue panel.
- **Requirements**: R1, R3, R4
- **Dependencies**: Unit 3 (Flask routes must exist)
- **Files**:
  - `services/pacs_simulator/app/static/index.html` (create)
- **Approach**:
  - Single `.html` file; no build step, no npm, no external CDN dependencies beyond one Google Font import (optional).
  - Drag-and-drop zone: `dragover`/`drop` events on a styled `<div>`; also accept `<input type="file" multiple accept=".dcm">`. On drop/select, POST each file individually to `/api/send` as `FormData`.
  - Send queue panel: `setInterval(() => fetch('/api/queue').then(...), 3000)`. Render a table row per item: filename, status badge (queued=grey, sending=blue spinner, done=green, failed=red + error tooltip).
  - CSS: Inline `<style>` block. Status badge colours match admin dashboard: received/grey, anonymising/blue, anonymised/green, restoring/amber, restored/purple, failed/red. Keep styling minimal but polished.
  - Layout: Two-column on desktop (send zone left, send queue right). Single column on mobile.
- **Test scenarios** (manual/visual):
  - Dropping a `.dcm` file on the zone shows it in the queue with status `queued` within 1s
  - Queue row transitions: queued → sending → done without page reload
  - Failed send shows red badge and error text
  - Multiple files dropped together appear as separate queue rows

---

### Unit 5 — Frontend: studies panel and action buttons

- **Goal**: Studies panel with live polling, status badges, and Send Back / Download buttons.
- **Requirements**: R5–R14
- **Dependencies**: Unit 4 (index.html already exists; this extends it)
- **Files**:
  - `services/pacs_simulator/app/static/index.html` (modify)
- **Approach**:
  - Studies panel: `setInterval(() => fetch('/api/studies').then(...), 4000)`. Render a table row per study: alias ID (first 8 chars), status badge, `updated_at` formatted as `HH:MM:SS`.
  - Status badge colours: received=grey, anonymising=blue pulse, anonymised=green, delivered=green (lighter), restoring=amber pulse, restored=purple.
  - **Download Anonymised**: shown when status is `anonymised` or `delivered`. `<a href="/api/studies/{id}/anonymised" download>` tag — browser handles the save.
  - **Download Restored**: shown when status is `restored`. Same pattern pointing to `/api/studies/{id}/restored` (if endpoint exists) or omit if gateway doesn't expose it yet.
  - **Send Back →**: shown when status is `anonymised` or `delivered`. On click: POST `/api/studies/{alias_id}/restore`. Button disabled + spinner CSS during in-flight request. On success: update local status optimistically to `restoring`. On error: show inline error message.
  - `Send Back →` disables only the specific row's button, not the whole panel.
  - Auto-refresh: polling replaces the table contents without a full page reload.
- **Test scenarios** (manual/visual):
  - Studies list updates every 4s without page reload
  - Status badges display correct colour per status value
  - `Send Back →` button is disabled and shows spinner during POST
  - After successful Send Back, study status badge changes to `restoring` within one poll cycle
  - `Download Anonymised` button triggers browser file download
  - Studies with `restored` status show purple badge; no Send Back button

---

### Unit 6 — Docker Compose integration

- **Goal**: Add `pacs-simulator` service to `docker-compose.yml` with `profiles: [pacs_simulator]` so it is opt-in but fully wired.
- **Requirements**: R17, R18, R19, R20
- **Dependencies**: Units 1–5 (Dockerfile must exist)
- **Files**:
  - `docker-compose.yml` (modify)
  - `.env.example` (modify — add PACS simulator env vars)
- **Approach**:
  - Add service `pacs-simulator` at the bottom of `docker-compose.yml`:
    ```yaml
    pacs-simulator:
      profiles: [pacs_simulator]
      build:
        context: services/pacs_simulator
        dockerfile: Dockerfile
      environment:
        GATEWAY_URL: http://gateway:8000
        DICOM_SCP_HOST: dicom-scp
        DICOM_SCP_PORT: 11112
        ADMIN_USERNAME: admin
        ADMIN_PASSWORD: ${AUTH_ADMIN_PASSWORD}   # plain-text password (not hash)
      ports:
        - "3002:3002"
      networks:
        - frontend
      depends_on:
        gateway:
          condition: service_healthy
        dicom-scp:
          condition: service_healthy
    ```
  - `ADMIN_PASSWORD` is the **plaintext** password (e.g., `admin`), not the argon2 hash. A new env var `AUTH_ADMIN_PASSWORD` should be added to `.env` and `.env.example`.
  - No `healthcheck` needed for demo scope.
  - The service uses only the `frontend` network — it calls `gateway:8000` and `dicom-scp:11112`, both already on `frontend`.
  - Add to `.env.example`: `AUTH_ADMIN_PASSWORD=admin  # plaintext password for PACS simulator auto-login`.
  - No Makefile target needed — `docker compose up pacs-simulator` is the documented invocation.
- **Test scenarios**:
  - `docker compose --profile pacs_simulator up pacs-simulator --build` starts without error
  - Service not started by `docker compose up` (no profile)
  - `http://localhost:3002` serves the UI
  - `http://localhost:3002/api/studies` returns gateway studies JSON (validates proxy wiring)

---

## Sequencing

```
Unit 1 (scaffold + auth)
  └─ Unit 2 (send queue)
       └─ Unit 3 (Flask + proxy routes)
            ├─ Unit 4 (frontend drag-drop UI)
            │    └─ Unit 5 (studies panel + buttons)
            └─ Unit 6 (Docker Compose) ← can start in parallel with Unit 4
```

Units 4, 5, and 6 all depend on Unit 3. Units 4 and 6 can be done in parallel.

## Test File Paths

| Unit | Test file path |
|------|---------------|
| U1 auth | `services/pacs_simulator/tests/test_auth.py` |
| U2 queue | `services/pacs_simulator/tests/test_queue.py` |
| U3 Flask routes | `services/pacs_simulator/tests/test_routes.py` |
| U4/U5 frontend | Manual visual verification (no automated browser test) |
| U6 Docker | Manual `docker compose` verification |

Add `services/pacs_simulator/tests/__init__.py` (empty) so pytest discovers the package.

## Risk Log

| Risk | Mitigation |
|------|-----------|
| pynetdicom C-STORE blocks Flask worker thread | Send loop runs in a `threading.Thread` (daemon), not in a request handler; Gunicorn `--threads 4` gives request handling headroom while the C-STORE thread runs |
| Large DICOM files (200–500 MB) time out proxy | Set `requests` timeout to 120s for download/upload; set Flask `MAX_CONTENT_LENGTH` to 600 MB |
| Token expiry during a long send session | `auth.reauthenticate()` called automatically on any 401; queue thread catches and retries once |
| `ADMIN_PASSWORD` in env is plaintext | Acceptable for demo-only container; documented in `.env.example` comment; not in production network |
| pynetdicom not installed in uv workspace venv | Covered by `pyproject.toml` dependencies — uv installs it for the `pacs_simulator` workspace member |

## Dependencies and Assumptions

- Platform is running and healthy (`make up` completed before `docker compose up pacs-simulator`)
- `frontend` Docker network already defined in `docker-compose.yml` — confirmed present
- `gateway:8000` and `dicom-scp:11112` both reachable on `frontend` network — confirmed present
- Gateway endpoint `POST /studies/{alias_id}/restore` accepts `multipart/form-data` with field name `file` — confirmed in `services/gateway/app/routers/studies.py:229`
- Gateway endpoint `GET /studies/{alias_id}/anonymised` streams binary content and transitions status to `delivered` — confirmed in `services/gateway/app/routers/studies.py:167`
- `AUTH_ADMIN_PASSWORD` (plaintext) must be added to `.env` alongside existing `AUTH_ADMIN_PASSWORD_HASH`
