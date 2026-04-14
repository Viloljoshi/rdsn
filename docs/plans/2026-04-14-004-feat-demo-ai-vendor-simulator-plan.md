---
title: "feat: Demo AI vendor simulator + PACS inbound SCP"
type: feat
status: completed
date: 2026-04-14
origin: docs/brainstorms/2026-04-14-005-demo-ai-vendor-pacs-simulator-requirements.md
---

# feat: Demo AI vendor simulator + PACS inbound SCP

## Overview

Wire up the missing ends of the C-STORE demo pipeline:
1. A new `ai-vendor-simulator` Docker Compose service that acts as a mock AI vendor SCP —
   receives an anonymised study, waits a few seconds, then C-STOREs a DICOM Basic Text SR
   back to the platform's DICOM SCP.
2. An inbound C-STORE SCP added to `pacs-simulator` so it can receive the re-identified
   result delivered by the platform's result engine.
3. Docker Compose + env wiring for both services.

This closes the loop on the full demo: PACS → platform → AI vendor → platform → PACS.

## Problem Frame

(see origin: docs/brainstorms/2026-04-14-005-demo-ai-vendor-pacs-simulator-requirements.md)

- `forward_engine` delivers anonymised studies via C-STORE to the configured destination —
  but no vendor is listening during the demo.
- The platform's result engine delivers re-identified SRs back to the PACS via C-STORE —
  but `pacs-simulator` has no C-STORE receiver port.

## High-Level Design

*This illustrates the intended approach and is directional guidance for review, not
implementation specification. The implementing agent should treat it as context, not code
to reproduce.*

```
┌─────────────────────────────────────────────────────────────────────────────────────┐
│ Demo pipeline (all via C-STORE)                                                     │
│                                                                                     │
│ pacs-simulator UI                                                                   │
│   └─ POST /api/send ──► queue.py (SCU) ──► dicom-scp :11112  (receives study)      │
│                                                ↓ anon-engine                       │
│                                           forward-engine                            │
│                                                ↓ C-STORE                            │
│                                     ai-vendor-simulator :11115  (receives study)   │
│                                          (wait 3 s)                                 │
│                                          build DICOM SR with same StudyInstanceUID │
│                                                ↓ C-STORE                            │
│                                          dicom-scp :11112  (receives SR → result)  │
│                                                ↓ result-engine                     │
│                                          re-identify + C-STORE                     │
│                                                ↓ C-STORE                            │
│                                     pacs-simulator :11113  (receives result)       │
│                                          ↓                                          │
│                                     pacs-simulator UI "Received Results" section   │
└─────────────────────────────────────────────────────────────────────────────────────┘
```

## Requirements Trace

| Requirement | Implementation Unit |
|---|---|
| R1 — ai-vendor-simulator C-STORE SCP | Unit 1 |
| R2 — accept C-STORE, acknowledge receipt | Unit 1 |
| R3 — generate DICOM Basic Text SR after delay | Unit 1 |
| R4 — SR carries same Study Instance UID | Unit 1 |
| R5 — SR C-STORed back to platform DICOM SCP | Unit 1 |
| R6 — logging at each step | Unit 1 |
| R7 — pacs-simulator inbound C-STORE SCP on port 11113 | Unit 2 |
| R8 — accept inbound C-STORE, store in memory | Unit 2 |
| R9 — pacs-simulator UI "Received Results" section | Unit 2 |
| R10 — Docker Compose service for ai-vendor-simulator | Unit 3 |
| R11 — .env.example documents new env vars | Unit 3 |
| R12 — demo routing rule via dashboard (operator step, not code) | Unit 3 notes |

## Context & Research

### pacs_simulator startup

- Flask/Gunicorn: `gunicorn app.main:app --bind 0.0.0.0:3002 --workers 1 --threads 4`
- Existing background thread pattern: `services/pacs_simulator/app/queue.py` lines 376-378:
  `threading.Thread(target=_worker, daemon=True, name="dicom-send-worker")` started at module import
- `events.broadcast(payload)` is available for SSE pushes to connected UI clients
- The new inbound SCP must follow the same daemon thread pattern to be started when the module is
  imported — safe with `--workers 1`

### pynetdicom non-blocking SCP pattern (from dicom_scp)

- `ae.start_server(("0.0.0.0", port), block=False)` returns a server handle
- Handler registered via `ae.add_supported_context(AllStoragePresentationContexts)` +
  `on_c_store` handler function
- `AllStoragePresentationContexts` from `pynetdicom.sop_class` accepts all storage SOP classes

### SCU pattern (from forward_engine egress.py and queue.py)

- `ae.associate(host, port, ae_title=ae_title, network_timeout=30)`
- `assoc.send_c_store(ds)` — `ds` is a `pydicom.Dataset`
- `assoc.release()` after sends

### DICOM SR minimum tags (for `ai-vendor-simulator`)

Required for Basic Text SR (`1.2.840.10008.5.1.4.1.1.88.11`) that `dicom_scp` handler detects:

- `SOPClassUID = "1.2.840.10008.5.1.4.1.1.88.11"` (Basic Text SR)
- `SOPInstanceUID` — freshly generated with `generate_uid()`
- `StudyInstanceUID` — **must match the received study** (platform routes by this)
- `SeriesInstanceUID` — freshly generated
- `Modality = "SR"`
- `PatientID`, `PatientName` — can be anonymised values; the platform re-identifies from `alias_id`
- `ContentSequence` — minimal sequence item with `TextValue` containing the mock report
- File meta: `MediaStorageSOPClassUID`, `MediaStorageSOPInstanceUID`, `TransferSyntaxUID`

The `dicom_scp` handler detects SRs via `_AI_RESULT_SR_PREFIX = "1.2.840.10008.5.1.4.1.1.88."`
check in `services/dicom_scp/dicom_scp/handler.py` — no handler changes needed.

### Docker network topology

- `ai-vendor-simulator` needs:
  - `frontend` network: to receive from `forward-engine` (forward_engine is on frontend for
    outbound) and to reach `dicom-scp` for the SR send-back
  - `monitoring` network: for Prometheus scraping (optional but consistent with pattern)
- `pacs-simulator` already on `frontend` and `backend` — adding port 11113 is a ports mapping
  only, no network changes

### result_return_ae_override

- JSONB field on `routing_rules` configured via the dashboard
- Shape: `{"ae_title": "PACS_SIM", "host": "pacs-simulator", "port": 11113}`
- Operator sets this before running the demo — no code needed

## Key Technical Decisions

- **DICOM SR (not PDF)**: `1.2.840.10008.5.1.4.1.1.88.11` is already detected by the handler.
  Encapsulated PDF would require extending SOP class detection logic. SR achieves the demo
  goal with zero platform changes. (see origin: Key Decisions)
- **New service over extending pacs_simulator**: Keeps concerns separated; the AI vendor
  appears as a named container in `docker compose ps` during the demo. (see origin: Key Decisions)
- **Daemon thread for pacs_simulator SCP**: Consistent with the existing `queue.py` worker
  thread pattern. Safe with `--workers 1`. Starts at module import time.
- **`frontend` network only for ai-vendor-simulator**: `forward_engine` reaches it (both on
  `frontend`), and it reaches `dicom-scp` (also on `frontend`). No `backend` needed.
- **In-memory result store in pacs_simulator**: No persistent storage across restarts — demo
  only. Results stored as a list of dicts (filename, timestamp, SOP class description).

## Scope Boundaries

- C-STORE only — no STOW-RS, no webhook result paths
- DICOM SR only — not Encapsulated PDF, not GSPS, not SEG
- No authentication on `ai-vendor-simulator` SCP (demo-only, internal network)
- No persistent result storage across container restarts in pacs_simulator
- Minimal UI change: simple received results list only, no DICOM viewer or download
- `result_return_ae_override` is operator-configured via dashboard — not automated
- The STOW-RS result ingest path (`/results/{alias_id}`) is unchanged

## Implementation Units

- [x] **Unit 1: ai-vendor-simulator service**

  **Goal:** New Docker service — a DICOM C-STORE SCP that receives a study, waits a
  configurable delay, builds a minimal DICOM Basic Text SR with the same Study Instance UID,
  and C-STOREs it back to the platform's DICOM SCP.

  **Requirements:** R1, R2, R3, R4, R5, R6

  **Dependencies:** None — standalone service

  **Files:**
  - Create: `services/ai_vendor_simulator/` (new top-level service directory)
  - Create: `services/ai_vendor_simulator/ai_vendor_simulator/__init__.py`
  - Create: `services/ai_vendor_simulator/ai_vendor_simulator/main.py` — SCP entrypoint
  - Create: `services/ai_vendor_simulator/Dockerfile`
  - Create: `services/ai_vendor_simulator/pyproject.toml`

  **Approach:**
  - `main.py` starts a non-blocking `ae.start_server(("0.0.0.0", SCP_PORT), block=False)`
    with `AllStoragePresentationContexts` to accept any SOP class
  - `on_c_store` handler callback: receives one dataset at a time; accumulates datasets
    per `StudyInstanceUID` in a module-level dict (thread-safe with a lock)
  - After the last file in an association (use `EVT_CONN_CLOSE` or a post-store delayed job
    approach): wait `AI_PROCESSING_DELAY_SECONDS` seconds, then call `_send_sr_result(study_uid)`
  - `_send_sr_result`: builds a minimal `FileDataset` with SOP class
    `1.2.840.10008.5.1.4.1.1.88.11`, carries over `StudyInstanceUID`, generates fresh
    SOP/Series instance UIDs, sets `Modality = "SR"`, sets `ContentSequence` with a
    single text item containing the mock report string
  - Logs: `study received (N files)`, `SR generated`, `SR sent to <host>:<port>`
  - Environment variables (with defaults):
    - `SCP_AE_TITLE` (default: `AI_VENDOR`)
    - `SCP_PORT` (default: `11115`)
    - `PLATFORM_SCP_HOST` (default: `dicom-scp`)
    - `PLATFORM_SCP_PORT` (default: `11112`)
    - `PLATFORM_SCP_AE_TITLE` (default: `DICOM_SCP`)
    - `AI_PROCESSING_DELAY_SECONDS` (default: `3`)
  - **SR send trigger**: use `EVT_CONN_CLOSE` (fired when the SCU closes the association) to
    know the study delivery is complete. Spawn a `threading.Thread` to sleep + send SR so the
    handler returns immediately.
  - `Dockerfile`: `python:3.12-slim-bookworm` (no Alpine), installs `pydicom` and
    `pynetdicom` only, `CMD ["python", "-m", "ai_vendor_simulator.main"]`
  - `pyproject.toml`: minimal — `[project]` with `name`, `version`, `dependencies`

  **Patterns to follow:**
  - `services/dicom_scp/dicom_scp/main.py` — non-blocking `ae.start_server`, `EVT_C_STORE` handler
  - `services/forward_engine/forward_engine/egress.py` — `send_cstore()` SCU pattern
  - `services/pacs_simulator/Dockerfile` — `python:3.12-slim-bookworm`, `uv` install style (or pip)

  **Test scenarios:**
  - Happy path: `on_c_store` handler accumulates datasets per `StudyInstanceUID`; `EVT_CONN_CLOSE`
    triggers a thread that calls `_send_sr_result` after the configured delay
  - Happy path: generated SR has `SOPClassUID == "1.2.840.10008.5.1.4.1.1.88.11"` and
    `StudyInstanceUID` matching the received study
  - Happy path: SR is C-STORed to `PLATFORM_SCP_HOST:PLATFORM_SCP_PORT` with correct AE title
  - Error path: if `ae.associate()` fails (platform SCP not reachable), logs error and does not
    crash the service
  - Config: `SCP_PORT`, `AI_PROCESSING_DELAY_SECONDS`, and `PLATFORM_SCP_HOST` are read from
    environment variables with correct defaults

  **Verification:**
  - `docker compose up ai-vendor-simulator` starts without errors
  - `docker compose logs ai-vendor-simulator` shows "SCP listening on port 11115"
  - Sending a study from pacs-simulator UI causes `ai-vendor-simulator` logs to show
    "study received", "SR generated", "SR sent"

---

- [x] **Unit 2: pacs-simulator inbound C-STORE SCP + "Received Results" UI**

  **Goal:** Add a DICOM C-STORE SCP to `pacs-simulator` that receives re-identified results
  delivered by the platform. Results are stored in memory and surfaced in the UI.

  **Requirements:** R7, R8, R9

  **Dependencies:** Unit 1 (conceptual, not code — needed for end-to-end verification)

  **Files:**
  - Create: `services/pacs_simulator/app/scp.py` — inbound SCP module
  - Modify: `services/pacs_simulator/app/config.py` — add `SCP_PORT`, `SCP_AE_TITLE`
  - Modify: `services/pacs_simulator/app/main.py` — import `scp` module at startup
  - Modify: `services/pacs_simulator/app/main.py` — add `GET /api/results` endpoint
  - Modify: `services/pacs_simulator/app/static/index.html` — add "Received Results" section

  **Approach:**

  `scp.py`:
  - Module-level `_results: list[dict]` with a `threading.Lock()`
  - Each received file stored as `{"filename": "<sop_instance_uid>.dcm", "timestamp": ..., "sop_class_desc": ...}`
  - `SOP_CLASS_NAMES` dict mapping common SOP class UIDs to human-readable names (SR → "Basic Text SR", etc.)
  - Non-blocking `ae.start_server(("0.0.0.0", SCP_PORT), block=False, ae_title=SCP_AE_TITLE)`
    with `AllStoragePresentationContexts`
  - `on_c_store` handler: append to `_results`, call `_broadcast({"type": "result_received", ...})`
    for live UI update, log "result received: <sop_class_desc>"
  - `get_results() -> list[dict]` public function (newest first)
  - `_scp_thread` daemon thread started at module import (same pattern as `queue.py` lines 376-378)
    — actually `ae.start_server(block=False)` returns immediately so no thread is needed; the handler
    callbacks run in pynetdicom's internal threads. Just start the server at module level.

  `config.py` additions:
  - `SCP_PORT: int = int(os.environ.get("PACS_SCP_PORT", "11113"))`
  - `SCP_AE_TITLE: str = os.environ.get("PACS_SCP_AE_TITLE", "PACS_SIM")`

  `main.py` changes:
  - Import `scp` alongside existing `from . import auth, config, events, queue`
    (importing `scp` triggers server startup at module load)
  - Add `GET /api/results` route that returns `jsonify(scp.get_results())`

  `index.html` changes:
  - Add a "Received Results" card/section below the existing queue panel
  - Listen for SSE `result_received` events to append entries without polling
  - Display: filename, timestamp, SOP class description per entry
  - Keep it minimal — no viewer, no download button

  **Patterns to follow:**
  - `services/pacs_simulator/app/queue.py` — module-level state + lock + `_broadcast()`
  - Non-blocking SCP pattern from `dicom_scp/main.py`
  - SSE event broadcast pattern: `events.broadcast({"type": "result_received", ...})`
  - Existing UI card structure in `static/index.html` for visual consistency

  **Test scenarios:**
  - Happy path: `scp.py` SCP starts without error on configured port; `scp.get_results()` returns
    empty list initially
  - Happy path: `on_c_store` handler appends a result entry with correct `filename`,
    `timestamp`, and `sop_class_desc`
  - Happy path: `GET /api/results` returns the list from `scp.get_results()`
  - Happy path: SSE `result_received` event is broadcast when a file is received
  - Edge case: multiple files received across multiple associations all appear in the list
  - Error path: SCP port already in use — logged clearly; service should fail fast at startup

  **Verification:**
  - `docker compose logs pacs-simulator` shows "Inbound SCP listening on port 11113"
  - `curl http://localhost:3002/api/results` returns `[]` when no results received
  - pacs-simulator UI shows "Received Results" section
  - After end-to-end demo run, result entry appears in the "Received Results" section

---

- [x] **Unit 3: Docker Compose + env wiring**

  **Goal:** Wire `ai-vendor-simulator` into Docker Compose, expose port 11113 for
  `pacs-simulator`, and document the new env vars in `.env.example`.

  **Requirements:** R10, R11, R12 (notes)

  **Dependencies:** Unit 1 and Unit 2 exist (Dockerfiles and configs must be written first)

  **Files:**
  - Modify: `docker-compose.yml`
  - Modify: `.env.example`

  **Approach:**

  `docker-compose.yml` — add `ai-vendor-simulator` service:
  ```yaml
  ai-vendor-simulator:
    profiles: [pacs_simulator]   # opt-in with pacs_simulator profile (demo only)
    build:
      context: .
      dockerfile: services/ai_vendor_simulator/Dockerfile
    environment:
      SCP_AE_TITLE: ${AI_VENDOR_AE_TITLE:-AI_VENDOR}
      SCP_PORT: ${AI_VENDOR_SCP_PORT:-11115}
      PLATFORM_SCP_HOST: dicom-scp
      PLATFORM_SCP_PORT: 11112
      PLATFORM_SCP_AE_TITLE: ${DICOM_AE_TITLE:-DICOM_SCP}
      AI_PROCESSING_DELAY_SECONDS: ${AI_PROCESSING_DELAY_SECONDS:-3}
    networks:
      - frontend
      - monitoring
    restart: unless-stopped
  ```

  `docker-compose.yml` — update `pacs-simulator` service:
  - Add `ports: - "127.0.0.1:11113:11113"` for the inbound SCP
  - Add env vars `PACS_SCP_PORT: 11113` and `PACS_SCP_AE_TITLE: PACS_SIM`
  - Add `depends_on: ai-vendor-simulator` (optional; helps ordering but not strictly required)

  `.env.example` additions:
  ```
  # AI Vendor Simulator (demo profile)
  AI_VENDOR_AE_TITLE=AI_VENDOR
  AI_VENDOR_SCP_PORT=11115
  AI_PROCESSING_DELAY_SECONDS=3

  # PACS Simulator inbound SCP (receives results from platform)
  PACS_SCP_PORT=11113
  PACS_SCP_AE_TITLE=PACS_SIM
  ```

  **Demo routing rule note (operator step, not code):**
  Before running the demo, create a destination + routing rule via the dashboard:
  - Destination: name=`AI Vendor Demo`, protocol=`cstore`, AE title=`AI_VENDOR`,
    host=`ai-vendor-simulator`, port=`11115`
  - Routing rule: destination=above, `result_return_ae_override` =
    `{"ae_title": "PACS_SIM", "host": "pacs-simulator", "port": 11113}`
  - This is manual config, not automated by this implementation.

  **Patterns to follow:**
  - Existing worker service definitions in `docker-compose.yml` (e.g., `anon-engine`,
    `forward-engine`) for environment and network structure
  - Existing `pacs-simulator` service block for profile/depends_on pattern

  **Test scenarios:**
  - `docker compose --profile pacs_simulator config` validates without errors
  - `docker compose --profile pacs_simulator up --build` starts all services cleanly
  - `docker compose --profile pacs_simulator ps` shows `ai-vendor-simulator` as running

  **Verification:**
  - `docker compose --profile pacs_simulator up` starts `pacs-simulator` and `ai-vendor-simulator`
  - `docker compose logs ai-vendor-simulator` shows the SCP startup log
  - `docker compose logs pacs-simulator` shows the inbound SCP startup log on port 11113

## System-Wide Impact

- **No changes to the anonymisation or routing pipeline** — `dicom_scp`, `anon_engine`,
  `forward_engine`, `result_engine`, `gateway` are all unchanged.
- **pacs-simulator gains one new thread/server** at startup — low risk given `--workers 1`.
- **New `ai-vendor-simulator` service** is opt-in via `pacs_simulator` compose profile —
  zero impact on the base stack.
- **Port 11113 exposed on localhost** — demo only, not a production concern.

## Risks & Dependencies

| Risk | Mitigation |
|---|---|
| `EVT_CONN_CLOSE` fires before all datasets are stored (race) | pynetdicom delivers `EVT_C_STORE` before `EVT_CONN_CLOSE` in the same thread sequence; all stores complete before close fires |
| Study with multiple DICOM files treated as separate studies | Group by `StudyInstanceUID` in the handler's in-memory dict, fire SR send on `EVT_CONN_CLOSE` |
| pacs-simulator port 11113 conflicts with host services | `127.0.0.1:11113` binding; demo-only — acceptable |
| `AllStoragePresentationContexts` negotiation failure for SR SOP class | SR is a standard storage SOP; included in `AllStoragePresentationContexts`; no issue |
| SR `StudyInstanceUID` mismatch prevents result routing | Carry UID from the first received dataset; log the UID for debugging |

## Sources & References

- Origin: `docs/brainstorms/2026-04-14-005-demo-ai-vendor-pacs-simulator-requirements.md`
- pacs_simulator send worker: `services/pacs_simulator/app/queue.py`
- pacs_simulator Flask app: `services/pacs_simulator/app/main.py`
- pacs_simulator config: `services/pacs_simulator/app/config.py`
- DICOM SCP handler: `services/dicom_scp/dicom_scp/handler.py`
- Forward engine SCU: `services/forward_engine/forward_engine/egress.py`
- Docker Compose pacs-simulator block: `docker-compose.yml` lines 583–614
