---
title: "feat: Study-Level DICOM Processing & Retrieval"
type: feat
status: completed
date: 2026-04-02
origin: docs/brainstorms/2026-04-02-001-study-level-processing-requirements.md
deepened: 2026-04-02
---

# feat: Study-Level DICOM Processing & Retrieval

## Overview

The current pipeline treats every incoming `.dcm` file as an independent unit. Each C-STORE overwrites `originals/{org_id}/{study_uid}.dcm`, meaning a 300-image CT study produces only one anonymised file — the last one received. This refactor re-architects the entire pipeline around the correct unit of work: the **study** (all SOP instances sharing a `StudyInstanceUID`). It also introduces retrieval paths (ZIP download and C-STORE push) and a multi-file restore pipeline.

## Problem Frame

A real PACS C-STORE transfer sends one DICOM association containing all files in a study. The system must accumulate all files, detect study completion, process all files as a batch, and expose the full anonymised study for retrieval. The current per-file overwrite is a correctness bug, not a design limitation. (see origin: `docs/brainstorms/2026-04-02-001-study-level-processing-requirements.md`)

## Requirements Trace

**Study Ingest**
- R1. Per-file MinIO storage under a per-study prefix keyed by `SOPInstanceUID`
- R2. New `receiving` status — study enters it on first file, remains until queued
- R3. `files_received` count and `last_file_received_at` timestamp tracked per study
- R4. Association-close (EVT_RELEASED) queues all studies in `receiving` that received ≥1 file in that association
- R5. Background timer (every 60s) queues `receiving` studies idle for >5 minutes (fallback)
- R6. At-most-once queuing — duplicate enqueue attempts are no-ops

**Anonymisation**
- R7. Anon engine enumerates all files under the study prefix at execution time
- R8. All anonymised files share `alias_id` and `alias_study_uid`; each gets a new `SOPInstanceUID`
- R9. Anonymised files stored under per-`alias_id` prefix
- R10. Status advances to `anonymised` only after all files processed

**Retrieval**
- R11. `GET /studies/{alias_id}/anonymised` streams a ZIP of all anonymised files
- R12. `POST /studies/{alias_id}/deliver` enqueues a C-STORE push job; returns 202
- R13. ZIP download also advances status to `delivered`

**Restore**
- R14. `POST /studies/{alias_id}/restore` accepts a ZIP upload; restore engine unpacks per-file
- ~~R15. C-STORE restore path~~ — **cut from scope** (see Scope Boundaries). Only ZIP restore is supported in this iteration.
- R16. Restore complete only after all files re-injected

## Scope Boundaries

- Per-file download endpoints are out of scope
- WADO-RS / DICOMweb is out of scope
- Study-level progress tracking (e.g. 150/300 anonymised) is out of scope
- `org_id` isolation model is unchanged
- `SOPInstanceUID` is NOT added to the PHI extraction set; UIDs change permanently through the pipeline (acceptable for demo scope)
- Multi-association fragmented ingest: if a PACS sends files across two associations, only files present at anon-engine execution time are processed. This is a known demo-scope limitation; document it in the runbook.
- **R15 (C-STORE restore ingest) is out of scope for this iteration.** The per-file C-STORE restore path has a multi-file status collision bug (per-file jobs 2..N skip silently after job 1 advances status to `restored`). Fixing it correctly requires a `files_restored` counter and completion detection logic that adds meaningful scope. Only ZIP restore (`POST /studies/{alias_id}/restore`) is supported. C-STORE restore can be a follow-on feature.

## Context & Research

### Relevant Code and Patterns

- **SCP handler factory:** `services/dicom_scp/dicom_scp/handler.py` — `make_store_handler(deps...)` closure; all external deps injected. The association tracking dict must be passed as an additional injected dependency.
- **Current MinIO key (originals):** `{org_id}/{study_uid}.dcm` — must change to `{org_id}/{study_uid}/{sop_instance_uid}.dcm`
- **Current MinIO key (anonymised):** `{org_id}/{alias_id}.dcm` — must change to `{org_id}/{alias_id}/{anon_sop_uid}.dcm`
- **Current job payload (anon_jobs):** `{"org_id", "study_uid", "s3_key"}` — `s3_key` is dropped; prefix is derived at execution time
- **Current job payload (restore_jobs):** `{"org_id", "alias_id", "s3_key", "actor"}` — `s3_key` changes to `zip_s3_key`
- **Current SCP startup:** `ae.start_server(block=True)` in `main.py:84` — must switch to `block=False` to free the main thread for background loops
- **pynetdicom event registration:** handlers list at `main.py:43–47` — must add `EVT_RELEASED`, `EVT_ABORTED` alongside existing `EVT_C_STORE`, `EVT_C_ECHO`
- **Per-association tracking:** `id(event.assoc)` is a stable key for the association lifetime; handlers for the same association run on the same OS thread; handlers across associations are concurrent → requires `threading.Lock` on the shared dict
- **Background loop pattern:** `services/pacs_simulator/app/queue.py` — daemon thread using `stop_event.wait(timeout=interval)` (not `time.sleep`) for clean shutdown
- **C-STORE SCU pattern:** `services/pacs_simulator/app/queue.py::_send_dicom()` — fresh `AE` instance per send, one association per study, loop over files, `send_c_store(ds)` returns `None` on connection loss
- **Atomic status guard:** `WHERE status = 'expected_predecessor'` conditional UPDATE on all transitions
- **`xmax = 0` trick** for detecting true INSERT vs ON CONFLICT UPDATE — used in handler.py upsert
- **Status enum:** `packages/shared/shared/study_status.py` — must stay in sync with DB CHECK constraint
- **Queue names:** `packages/shared/shared/queue_names.py` — new `DELIVER_JOBS` and `DELIVER_JOBS_PROCESSING` must be added here
- **Lifespan + background tasks institutional note:** Background timers started in FastAPI `lifespan` are invisible to `httpx.ASGITransport` — use `starlette.testclient.TestClient` or `asgi-lifespan.LifespanManager` when testing lifespan-dependent behaviour (source: `docs/solutions/test-failures/uv-workspace-pytest-fastapi-asgi-lifespan-2026-03-31.md`)
- **Gateway `_mark_delivered` background task:** fires on ASGI send, not on client fully receiving — accept this behaviour for demo scope
- **Gateway download endpoint:** `services/gateway/app/routers/studies.py::download_anonymised` lines 190–210 — key derivation `{org_id}/{alias_id}.dcm` will be replaced with prefix enumeration + streaming ZIP

### Institutional Learnings

- MinIO server image ships `curl` only (no `wget`, no `mc`). Any healthcheck or test fixture must use `curl -f http://localhost:9000/minio/health/live`. (source: `docs/solutions/build-errors/docker-compose-healthcheck-postgres-minio-2026-03-31.md`)

### External References

- **pynetdicom EVT_RELEASED:** fires on graceful association release; `event.assoc` carries the full Association object; `event.assoc.requestor.ae_title/address/port` available. EVT_ABORTED fires on abort — treat the same as EVT_RELEASED for study queuing.
- **pynetdicom `start_server(block=False)`:** returns a `ThreadedAssociationServer`; each association runs in its own OS thread; dynamic `bind/unbind` available at runtime.
- **`stream-zip` library (uktrade/stream-zip):** streaming ZIP assembly without buffering; takes an iterable of `(name, mtime, perms, ZIP_64, chunks_iter)` tuples; MinIO `response.stream(chunk_size)` feeds directly into the chunks iterator. Always use `ZIP_64` — DICOM studies can exceed 4 GB.
- **Gateway streaming uploads:** Pass `file.file` (Starlette-spooled `SpooledTemporaryFile`) directly to `minio.put_object(bucket, key, file.file, length=file_size)` — avoids loading the full ZIP into Python heap. Seek to end then rewind to obtain `file_size`.
- **nginx config:** `X-Accel-Buffering: no` response header disables nginx proxy buffering for streaming ZIP downloads. `client_max_body_size 600m` must be set for ZIP restore uploads.

## Key Technical Decisions

- **Drop `s3_key` from `anon_jobs` payload:** The engine derives the prefix from `org_id` + `study_uid` and calls `minio.list_objects("originals", prefix=...)` at execution time. This is simpler and ensures files from any association are included if they landed before the engine runs.

- **Extend `dicom_scp` service for C-STORE SCU delivery (instead of new service):** `dicom_scp` already depends on pynetdicom and the SCU pattern is already implemented in `pacs_simulator/app/queue.py`. Adding a `deliver_jobs` consumer loop to `dicom_scp/main.py` avoids a new service, Dockerfile, and compose entry. The main thread switches from `block=True` to `block=False`, then runs both the timer loop and the deliver consumer loop as daemon threads.

- **`id(event.assoc)` as per-association key:** Stable for the full association lifetime; safe to pop from the registry in EVT_RELEASED/EVT_ABORTED because pynetdicom keeps the Association object alive until those handlers return. A `threading.Lock` guards the shared dict because handlers for different associations run concurrently.

- **EVT_ABORTED also triggers enqueue:** Files stored before an abort are valid. A PACS may abort after successfully sending all files (timeout, crash). Re-queuing on abort with the R6 at-most-once guard is safe and avoids 5-minute delays for aborted-but-complete sends.

- **`alias_study_uid` stored in `studies` table, indexed:** Required for the restore C-STORE path. The anon engine sets it after processing. The SCP looks it up on every incoming C-STORE to decide original-ingest vs restore-ingest routing.

- **Restore accepts ZIP; gateway writes ZIP to MinIO; restore engine unpacks:** Keeps the gateway thin and stateless. The restore engine already reads from MinIO — adding ZIP unpack there is consistent. The job payload adds `zip_s3_key`.

- **Manifest hash for `sha256_original` / `sha256_anonymised`:** Compute SHA-256 over a canonically sorted list of `(sop_instance_uid, file_sha256)` pairs. Store as the study-level checksum. This preserves the columns' meaning without adding a per-file audit table (which is deferred to future scope).

- **`files_received` increment is a server-side SQL expression:** `UPDATE studies SET files_received = files_received + 1, last_file_received_at = %s WHERE org_id = %s AND study_instance_uid = %s` — never a read-modify-write in application code.

- **`receiving` inserts into the DB only after first file is successfully stored:** Matches the brainstorm decision. If MinIO write fails before the upsert, no DB row is created.

- **`add stream-zip` to gateway pyproject.toml; not to shared:** The streaming ZIP dependency is gateway-specific.

- **R6 at-most-once guard uses conditional DB UPDATE, not Redis SETNX:** `UPDATE WHERE status='receiving'` is atomic in PostgreSQL (row-level lock), eliminates a second source of truth in Redis, and requires no TTL management. It is strictly better than SETNX for this use case. However: if the process crashes after the UPDATE succeeds but before the RPUSH completes, the study is stuck in `received` with no job in the queue. The timer's `WHERE status='receiving'` guard misses it. The anon engine's periodic orphan scan must cover `WHERE status='received' AND updated_at < now() - INTERVAL '5 min'` — see Risks table.

- **`files_received` atomic increment via server-side SQL expression is confirmed correct:** PostgreSQL's row-level lock serialises concurrent `UPDATE SET files_received = files_received + 1` statements on the same row. No application-level locking is needed. The upsert `ON CONFLICT DO UPDATE SET files_received = studies.files_received + 1` is also atomic per statement. (Confirmed against PostgreSQL READ COMMITTED isolation — no lost-update anomaly possible.)

- **`ALTER TABLE ADD COLUMN` is safe on a live table in PostgreSQL 17:** Adding a nullable column with a constant default is metadata-only since PostgreSQL 11 — no table rewrite, no full table lock beyond a brief catalog update. The migration can run with the services running.

## Open Questions

### Resolved During Planning

- **How to track per-association study UIDs:** `id(event.assoc)` → `set[study_uid]` in a module-level `dict` protected by a `threading.Lock`. Populated in EVT_C_STORE, consumed in EVT_RELEASED/EVT_ABORTED.
- **C-STORE deliver: inline vs queued:** Must be queued. A 300-file push at 10 MB/s takes ~90 seconds — blocking an async gateway worker is incorrect. Gateway enqueues to `deliver_jobs`; `dicom_scp` deliver consumer loop handles the actual push.
- **`alias_study_uid` lookup coverage:** Add `alias_study_uid TEXT` column to `studies` table with a standalone index. The SCP queries `WHERE alias_study_uid = %s` to detect restore-bound C-STOREs.
- **Restore API surface:** Gateway accepts `UploadFile` of a ZIP (not individual files). Restore engine unpacks. Same `POST /studies/{alias_id}/restore` route, content-type changes to `application/zip`.
- **ZIP upload memory safety:** `file.file.seek(0, 2)` + `file.file.tell()` to get size, then pass `file.file` directly to `put_object` — no `await file.read()`. Use the underlying `SpooledTemporaryFile` directly; `UploadFile.seek()` does not accept a whence argument.

### Deferred to Implementation

- **Orphan recovery for stale `anonymising` studies:** The existing startup orphan recovery in `anon_engine` re-queues jobs in `anon_jobs_processing`. Extend it to also detect studies stuck in `anonymising` for >10 minutes (query DB, re-queue). Implementation detail — design as a scheduled check inside the existing worker loop.
- **`alias_study_uid` migration window for in-flight jobs:** Any `anon_jobs_processing` entries using the old `{"s3_key": "..."}` payload format at deploy time will fail orphan recovery (payload shape mismatch). Mitigation: drain the queue before deploying (acceptable for demo — make up-down procedure).
- **Manifest hash ordering:** Sort by `sop_instance_uid` string before computing the aggregate SHA-256. Confirm this is deterministic across Python versions (it is — str comparison is stable).
- **`send_c_store` file path vs Dataset:** Prefer `assoc.send_c_store(file_path)` (pynetdicom 3.0.4 supports this) to avoid loading each .dcm into memory during deliver. Confirm correct transfer syntax negotiation.
- **nginx `client_max_body_size` setting:** Add to `infra/nginx/` config (if present) or document in runbook. Check if a reverse proxy config file exists.

## High-Level Technical Design

> *This illustrates the intended approach and is directional guidance for review, not implementation specification. The implementing agent should treat it as context, not code to reproduce.*

```mermaid
sequenceDiagram
    participant PACS
    participant SCP as dicom_scp (SCP+SCU)
    participant Redis
    participant Anon as anon_engine
    participant MinIO
    participant Ledger as secure_ledger
    participant GW as gateway
    participant RE as restore_engine
    participant Client

    Note over PACS,SCP: Study Ingest
    PACS->>SCP: EVT_C_STORE (file 1..N)
    SCP->>MinIO: put originals/{org}/{study}/{sop}.dcm
    SCP->>SCP: DB upsert, files_received++
    PACS->>SCP: EVT_RELEASED (association close)
    SCP->>Redis: RPUSH anon_jobs {org,study}
    SCP->>SCP: DB status: receiving → received

    Note over Redis,Anon: Anonymisation
    Anon->>Redis: BLMOVE anon_jobs
    Anon->>MinIO: list_objects originals/{org}/{study}/
    loop Each file
        Anon->>MinIO: get_object + anonymise
        Anon->>MinIO: put anonymised/{org}/{alias}/{anon_sop}.dcm
    end
    Anon->>Ledger: store PHI
    Anon->>SCP: DB UPDATE alias_id, alias_study_uid, status=anonymised

    Note over Client,GW: Retrieval — ZIP download
    Client->>GW: GET /studies/{alias}/anonymised
    GW->>MinIO: list_objects anonymised/{org}/{alias}/
    GW-->>Client: StreamingResponse (stream-zip)
    GW->>SCP: BackgroundTask: status → delivered

    Note over Client,GW: Retrieval — C-STORE push
    Client->>GW: POST /studies/{alias}/deliver {ae,host,port}
    GW->>Redis: RPUSH deliver_jobs
    GW-->>Client: 202 Accepted
    SCP->>Redis: BLMOVE deliver_jobs
    loop Each anonymised file
        SCP->>MinIO: get_object
        SCP->>PACS: C-STORE (SCU)
    end
    SCP->>SCP: DB status → delivered

    Note over Client,GW: Restore — ZIP upload
    Client->>GW: POST /studies/{alias}/restore (ZIP)
    GW->>MinIO: put processed/{org}/{alias}/restore.zip
    GW->>Redis: RPUSH restore_jobs
    GW-->>Client: 202 Accepted
    RE->>Redis: BLMOVE restore_jobs
    RE->>MinIO: get restore.zip → unpack per-file
    loop Each file
        RE->>Ledger: lookup PHI
        RE->>MinIO: put processed/{org}/{alias}/restored/{sop}.dcm
    end
    RE->>RE: DB status → restored

    Note over PACS,SCP: Restore — C-STORE path
    PACS->>SCP: EVT_C_STORE (processed file, alias_study_uid)
    SCP->>SCP: DB lookup alias_study_uid → alias_id
    SCP->>MinIO: put processed/{org}/{alias}/{sop}.dcm
    SCP->>Redis: RPUSH restore_jobs (per-file key)
```

## Implementation Units

- [ ] **Unit 1: Shared Infrastructure — Status Enum, DB Schema, Queue Names**

**Goal:** Establish the new `receiving` status, add `files_received`, `last_file_received_at`, and `alias_study_uid` columns to the `studies` table, and add `DELIVER_JOBS` constants to the shared queue names module.

**Requirements:** R1, R2, R3, R6, R15

**Dependencies:** None — must land before all other units.

**Files:**
- Modify: `packages/shared/shared/study_status.py`
- Modify: `packages/shared/shared/queue_names.py`
- Modify: `infra/postgres/ledger/init/01_schema.sql`
- Create: `infra/postgres/ledger/migrations/001_study_level_processing.sql`

**Approach:**
- Insert `receiving = "receiving"` into `StudyStatus` at the start of the enum — it is the new first state in the pipeline. The `is_terminal` property is unchanged.
- In `01_schema.sql`, update the `studies` CHECK constraint to include `'receiving'` alongside the existing values. Also add: `files_received INTEGER NOT NULL DEFAULT 0`, `last_file_received_at TIMESTAMPTZ`, `alias_study_uid TEXT`.
- Add a `CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_studies_alias_study_uid ON studies (alias_study_uid) WHERE alias_study_uid IS NOT NULL` — covers the restore C-STORE lookup path. **Important:** `CREATE INDEX CONCURRENTLY` cannot run inside a transaction block. The migration file must issue this statement in its own transaction (i.e., after a `COMMIT` that closes the `ALTER TABLE` transaction, or outside any `BEGIN` block entirely).
- The migration file (`001_study_level_processing.sql`) performs the same changes for existing deployments. It uses `ALTER TABLE studies ADD COLUMN IF NOT EXISTS ...` and `ALTER TABLE studies DROP CONSTRAINT IF EXISTS studies_status_check; ALTER TABLE studies ADD CONSTRAINT studies_status_check CHECK (status IN (...))`.
- In `queue_names.py`, add `DELIVER_JOBS = "deliver_jobs"` and `DELIVER_JOBS_PROCESSING = "deliver_jobs_processing"`. Also add `RESTORE_JOBS_PROCESSING` if missing (it is currently a string literal in `restore_engine`).
- The `01_schema.sql` file is the canonical schema for fresh installs; the migration file handles upgrades.

**Patterns to follow:**
- Existing `StudyStatus` enum in `packages/shared/shared/study_status.py`
- Existing `queue_names.py` constants pattern
- Existing `studies` table layout and index conventions in `01_schema.sql`

**Test scenarios:**
- Happy path: `StudyStatus("receiving")` creates the enum member without error; its string value is `"receiving"`.
- Happy path: `StudyStatus.is_terminal` returns `False` for `receiving`.
- Happy path: `DELIVER_JOBS` and `DELIVER_JOBS_PROCESSING` are importable from `queue_names`.
- Edge case: Inserting a study row with `status='receiving'` into the DB succeeds; inserting with `status='unknown'` raises a CHECK violation.
- Happy path: `files_received` defaults to 0 on INSERT; `alias_study_uid` defaults to NULL.

**Verification:**
- All existing service tests that import `StudyStatus` pass without modification.
- Fresh `docker compose up` (after `make destroy`) initialises the schema with the new columns and constraint.
- The migration SQL applies cleanly to a DB that has the old schema.

---

- [ ] **Unit 2: DICOM SCP — Multi-File Ingest + Association Lifecycle**

**Goal:** Store each received `.dcm` file under a per-SOP-instance key, track file counts atomically, and queue the study for anonymisation on association close (EVT_RELEASED/EVT_ABORTED) with a 5-minute timer fallback.

**Requirements:** R1, R2, R3, R4, R5, R6

**Dependencies:** Unit 1 (new `receiving` status and DB columns must exist).

**Files:**
- Modify: `services/dicom_scp/dicom_scp/handler.py`
- Modify: `services/dicom_scp/dicom_scp/main.py`
- Modify: `services/dicom_scp/dicom_scp/config.py`
- Test: `services/dicom_scp/tests/test_handler.py`
- Test: `services/dicom_scp/tests/test_main.py` (or create)

**Approach:**

*handler.py changes:*
- MinIO key changes from `{org_id}/{study_uid}.dcm` to `originals/{org_id}/{study_uid}/{sop_instance_uid}.dcm`. Extract `sop_instance_uid` from `event.dataset.SOPInstanceUID` (fall back to a `uuid4()` if absent).
- Replace the current single upsert + conditional enqueue logic with two operations:
  1. `INSERT INTO studies (..., status, files_received, last_file_received_at) VALUES (..., 'receiving', 1, now()) ON CONFLICT (org_id, study_instance_uid) DO UPDATE SET files_received = studies.files_received + 1, last_file_received_at = now()` — atomic increment, never a read-modify-write.
  2. Register the `(assoc_id, study_uid)` pair in the per-association registry (described below).
- Remove the `is_new_study` / job enqueue logic from the C-STORE handler entirely — enqueueing now happens in `EVT_RELEASED`/`EVT_ABORTED` handlers.

*Per-association registry (new module-level state in `main.py` or a new `tracker.py`):*
- `_assoc_registry: dict[int, set[str]] = defaultdict(set)` keyed by `id(event.assoc)`
- `_registry_lock: threading.Lock`
- `make_store_handler` receives the registry dict and lock as injected dependencies (same closure pattern as existing deps injection).
- `make_released_handler(registry, lock, redis_client, db_factory, org_id_resolver)`: pops the set for `id(event.assoc)`, runs `_enqueue_studies(study_uids, ...)` for any in `receiving` state.
- `make_aborted_handler(...)`: same logic as released handler — files stored before an abort are valid, enqueue them.
- `_enqueue_studies(study_uids, redis_client, db_factory)`: for each study_uid, attempt `UPDATE studies SET status='received' WHERE status='receiving' AND study_instance_uid=%s` — if `rowcount == 1`, RPUSH the job; if `rowcount == 0`, the study was already queued (R6 no-op). Job payload: `{"org_id": org_id, "study_uid": study_uid}`.

*Timer fallback (background daemon thread in `main.py`):*
- `start_server(block=False)` replaces `start_server(block=True)`.
- A `threading.Event` stop flag is created; a daemon thread runs the timer loop.
- Timer body: `SELECT study_instance_uid, org_id FROM studies WHERE status = 'receiving' AND last_file_received_at < now() - INTERVAL '5 minutes'` — enqueue each result via `_enqueue_studies`.
- Thread uses `stop_event.wait(timeout=60)` instead of `time.sleep`.
- `main.py` main thread blocks on `stop_event.wait()` (or `scp.serve_forever()` is replaced by a join). On `KeyboardInterrupt`, set stop flag and call `scp.shutdown()`.

*Config:*
- Add `completion_timer_interval_seconds: int = 60` and `completion_timer_idle_threshold_minutes: int = 5` to `DicomScpSettings`.
- Add `min_files_for_enqueue_on_abort: int = 1` to `DicomScpSettings`. The EVT_ABORTED handler only enqueues a study if `files_received >= min_files_for_enqueue_on_abort` for that association. Default 1 preserves current behaviour. **Known limitation:** if a PACS aborts mid-transfer (e.g., sends 50 of 300 files then aborts), the study is queued with only 50 files; R6 prevents re-queuing when the PACS reconnects. Raise `min_files_for_enqueue_on_abort` if the demo PACS is known to abort incorrectly. Document this in `docs/demo/DEMO_RUNBOOK.md`.

**Patterns to follow:**
- `make_store_handler` closure in `services/dicom_scp/dicom_scp/handler.py`
- Daemon thread pattern in `services/pacs_simulator/app/queue.py`
- Conditional UPDATE status transitions in `services/anon_engine/anon_engine/main.py`

**Test scenarios:**
- Happy path: `EVT_C_STORE` stores file to MinIO key `originals/{org}/{study}/{sop}.dcm`, upserts DB row with `status='receiving'`, `files_received=1`.
- Happy path: Second C-STORE for same study increments `files_received` to 2 (not 1) — confirms atomic SQL increment.
- Happy path: EVT_RELEASED with ≥1 file in the association → DB status advances to `received`, job pushed to `anon_jobs`.
- Happy path: EVT_ABORTED with stored files → same result as EVT_RELEASED.
- Edge case: EVT_RELEASED with 0 files in this association (empty association) → no DB row created, no job pushed.
- Edge case: EVT_RELEASED fires twice for the same study (e.g., timer races with EVT_RELEASED) → second enqueue is a no-op because `UPDATE WHERE status='receiving'` affects 0 rows.
- Edge case: Two concurrent associations for the same study → both EVT_RELEASED handlers can run concurrently; the `_registry_lock` prevents corruption; exactly one enqueue succeeds.
- Edge case: Timer fires for a study that EVT_RELEASED already queued → `UPDATE WHERE status='receiving'` affects 0 rows, no duplicate job.
- Error path: MinIO `put_object` raises `S3Error` → handler returns a DICOM failure status code (0xA700 or 0xC000), no DB upsert, no registry entry.
- Happy path: Background timer queries DB for idle `receiving` studies and enqueues them correctly.

**Verification:**
- A DICOM send of 5 files via `storescu` (or the PACS simulator) results in 5 files in MinIO under the correct prefix and `files_received=5` in the DB.
- Closing the association (or waiting >5 minutes) results in exactly one `anon_jobs` entry.

---

- [ ] **Unit 3: DICOM SCP — C-STORE Deliver SCU Worker**

**Goal:** Add a `deliver_jobs` consumer to the `dicom_scp` service that sends anonymised files to a remote PACS via C-STORE SCU. (The restore C-STORE ingest path — R15 — has been cut from scope; see Scope Boundaries.)

**Requirements:** R12

**Dependencies:** Units 1, 2 (service already running in non-blocking mode from Unit 2).

**Files:**
- Create: `services/dicom_scp/dicom_scp/deliver.py`
- Modify: `services/dicom_scp/dicom_scp/main.py`
- Test: `services/dicom_scp/tests/test_deliver.py`

**Approach:**

*Deliver worker (deliver.py):*
- Module function `run_deliver_worker(stop_event, redis_client, minio_client, db_factory, settings)` — follows the same BLMOVE loop pattern as `anon_engine/main.py`.
- Job payload: `{"org_id": "...", "alias_id": "...", "destination_ae": "...", "destination_host": "...", "destination_port": 11112, "actor": "..."}`.
- Worker body:
  1. List all objects under `anonymised/{org_id}/{alias_id}/` in MinIO.
  2. Create a fresh `AE(ae_title=settings.dicom_ae_title)` instance (separate from the SCP instance).
  3. Add requested contexts for each file's SOP class — read from the first file's dataset header; add `VerificationSOPClass` as a baseline.
  4. `assoc = ae.associate(host, port, ae_title=destination_ae)`.
  5. For each object key, call `assoc.send_c_store(file_path_or_ds)` — prefer passing the MinIO stream via a `BytesIO` wrapper.
  6. On `send_c_store` returning `None` (connection lost): break, mark status as `failed` (or leave in `delivering` for manual recovery — acceptable for demo scope).
  7. On success: `assoc.release()`, update DB status `anonymised → delivered` (conditional UPDATE `WHERE status IN ('anonymised', 'delivered')`).
- Introduce a new ephemeral `delivering` status or skip it — for demo scope, keep it simple: advance status to `delivered` only after all files are pushed successfully. If the worker crashes, the study stays in `received`/`anonymised` and the user can re-trigger.

*main.py:*
- Launch `run_deliver_worker` as a second daemon thread alongside the timer thread.

**Patterns to follow:**
- `services/pacs_simulator/app/queue.py::_send_dicom()` — existing SCU send pattern
- `services/anon_engine/anon_engine/main.py` — BLMOVE worker loop

**Test scenarios:**
- Happy path: Deliver worker dequeues a job, lists 3 anonymised files, sends each via C-STORE SCU, updates status to `delivered`.
- Error path: `send_c_store` returns `None` (connection lost mid-batch) → worker logs error, does NOT advance status to `delivered`.
- Error path: Destination PACS rejects a file (non-zero status) → worker logs the failure per-file and continues the batch; final status is `delivered` if all others succeeded (acceptable for demo scope — document this).
- Edge case: Deliver job for a study with 0 anonymised files in MinIO → worker logs warning, does NOT advance status.

**Verification:**
- `POST /studies/{alias_id}/deliver` returns 202, study eventually transitions to `delivered` in DB.
- A remote SCP (the PACS simulator) receives all anonymised files when a deliver job is processed.

---

- [ ] **Unit 4: Anon Engine — Study-Level Processing**

**Goal:** Refactor the anonymisation engine to process all files under a study prefix, write per-file anonymised output, store `alias_study_uid` to the DB, and compute a manifest hash as the study checksum.

**Requirements:** R7, R8, R9, R10

**Dependencies:** Unit 1 (`alias_study_uid` column, new job payload format), Unit 2 (files are stored under the new prefix before the job is enqueued).

**Files:**
- Modify: `services/anon_engine/anon_engine/main.py`
- Modify: `services/anon_engine/anon_engine/anonymise.py`
- Modify: `services/anon_engine/anon_engine/ledger_client.py`
- Test: `services/anon_engine/tests/test_anonymise.py`
- Test: `services/anon_engine/tests/test_main.py` (or create)

**Approach:**

*Job payload change:*
- Drop `s3_key` from the consumed payload. New minimum payload: `{"org_id": "...", "study_uid": "..."}`.
- `_process_job` calls `minio_client.list_objects("originals", prefix=f"{org_id}/{study_uid}/")` to enumerate all files.

*Per-file anonymisation loop:*
- Generate `alias_id` (UUID) and `alias_study_uid` (DICOM UID) once for the study — before the file loop.
- For each file:
  - Download, parse, extract PHI (existing `_extract_phi`/`_anonymise_dataset` logic).
  - Replace `StudyInstanceUID` with `alias_study_uid`; generate new `SOPInstanceUID` per-file.
  - Write to `anonymised/{org_id}/{alias_id}/{anon_sop_uid}.dcm`.
  - Accumulate `(original_sop_uid, sha256(original_bytes))` and `(anon_sop_uid, sha256(anon_bytes))` pairs.
- After all files: compute manifest hashes (SHA-256 of the JSON-serialised sorted list of pairs) for `sha256_original` and `sha256_anonymised`.
- One `ledger_client.store()` call per study (not per file) — the PHI dict is taken from the first file; tags that differ across files within a study are acceptable for demo scope (note this in implementation).

*DB update on completion:*
- Existing conditional UPDATE `WHERE status = 'anonymising'` — add `alias_study_uid = %s` to the SET clause.
- Status advances to `anonymised` only after the loop and manifest hash are complete (R10).

*Orphan recovery extension:*
- Existing startup recovery: re-queue jobs in `anon_jobs_processing`.
- Add a periodic check (every 5 minutes in the existing worker loop): `SELECT study_uid, org_id FROM studies WHERE status = 'anonymising' AND updated_at < now() - INTERVAL '10 minutes'` — re-queue these as anon jobs.

**Patterns to follow:**
- Existing `_process_job` / `_anonymise_dataset` in `services/anon_engine/anon_engine/anonymise.py`
- Existing conditional UPDATE transitions in `main.py`
- `minio_client.list_objects` — same MinIO SDK usage as existing `get_object` calls

**Test scenarios:**
- Happy path: A study with 3 files produces 3 anonymised files in MinIO under the correct prefix; all share the same `alias_id` and `alias_study_uid`; each has a unique `SOPInstanceUID`.
- Happy path: DB status advances to `anonymised` only after all 3 files are processed.
- Happy path: Manifest hash for `sha256_anonymised` is deterministic — same input files always produce the same hash.
- Edge case: Study with 1 file — behaves the same as multi-file (no special case).
- Edge case: `list_objects` returns an empty result (files deleted between enqueue and processing) → log warning, advance status to `anonymised` with 0 files (acceptable for demo scope).
- Error path: MinIO `get_object` fails on file 2 of 3 → log error, do NOT advance status to `anonymised`; leave in `anonymising` for orphan recovery.
- Integration: After Unit 2 stores 5 files and enqueues the job, the anon engine processes all 5 and the DB row has `status='anonymised'`, `alias_id` set, `alias_study_uid` set.

**Verification:**
- End-to-end: send 5 .dcm files via `storescu`, anon engine produces 5 files in `anonymised/` bucket, DB row shows `status=anonymised` with `alias_id` and `alias_study_uid` populated.

---

- [ ] **Unit 5: Restore Engine — ZIP-Based Multi-File Restore**

**Goal:** Accept a ZIP containing processed `.dcm` files (or individual per-file jobs from the C-STORE restore path), unpack each file, re-inject PHI, and store restored files. Status advances to `restored` only after all files are processed.

**Requirements:** R14, R15, R16

**Dependencies:** Unit 1 (new restore job payload shape).

**Files:**
- Modify: `services/restore_engine/restore_engine/restore.py`
- Modify: `services/restore_engine/restore_engine/main.py`
- Test: `services/restore_engine/tests/test_restore.py`

**Approach:**

*Job type on `restore_jobs` queue (ZIP only — R15 C-STORE path is cut):*
- ZIP restore: `{"org_id", "alias_id", "zip_s3_key": "processed/{org_id}/{alias_id}/restore.zip", "actor"}` — full study ZIP uploaded via gateway.

*ZIP unpack:*
- `minio_client.get_object("processed", zip_s3_key)` → wrap response bytes in `io.BytesIO` → open with `zipfile.ZipFile`.
- Iterate `zf.namelist()`. **Security:** sanitise each entry name with `entry_name = pathlib.Path(entry).name` before using it as a MinIO key component. Skip entries with an empty name (directory entries or path-only entries). This prevents ZIP path traversal attacks where a crafted entry name like `../../org/study/malicious.dcm` could overwrite arbitrary MinIO keys.
- For each valid `.dcm` entry: extract, parse, call `restore_phi(ds, phi_tags)`.
- Write restored file to `processed/{org_id}/{alias_id}/restored/{entry_name}`.
- On partial failure (a file in the ZIP fails PHI re-injection): log error, continue other files. After the loop, advance status to `restored` if ≥1 file succeeded, else leave in `restoring`.

*Per-file restore helper (internal — not a separate job type):*
- Existing `restore_phi(ds, phi_tags)` logic is unchanged.
- Compute `sha256_restored` as manifest hash (same approach as Unit 4) — only update this column after the full loop completes.

*Status guard:*
- Keep existing `WHERE status = 'restoring'` conditional UPDATE at the start.
- `status=restored` + `sha256_restored` are written only after the full loop completes (R16).

**Patterns to follow:**
- Existing `restore_phi` and job consume loop in `services/restore_engine/restore_engine/restore.py` and `main.py`
- `zipfile.ZipFile` with `io.BytesIO` — standard library, no new dependency

**Test scenarios:**
- Happy path: ZIP containing 3 .dcm files → 3 restored files written to MinIO, status=`restored`.
- Happy path: Per-file job (from C-STORE restore path) → 1 file restored, status=`restored`.
- Edge case: ZIP with 1 valid file and 1 corrupt file → valid file is restored; status still advances to `restored`; corrupt file error is logged.
- Edge case: Empty ZIP → log warning, do NOT advance status to `restored`.
- Error path: `get_object` on the ZIP key fails (file not in MinIO) → log error, do NOT advance status.
- Integration: Gateway uploads a ZIP of 3 files, restore engine processes all 3, DB shows `status=restored` and `sha256_restored` populated.

**Verification:**
- End-to-end with ZIP upload: POST restore ZIP → study eventually shows `status=restored`; MinIO contains 3 `restored/` files under the `processed` prefix.

---

- [ ] **Unit 6: Gateway — ZIP Download, Deliver Endpoint, ZIP Restore Upload**

**Goal:** Replace the single-file download with a streaming ZIP, add `POST /studies/{alias_id}/deliver`, and update `POST /studies/{alias_id}/restore` to accept a ZIP upload.

**Requirements:** R11, R12, R13, R14

**Dependencies:** Units 1–5 (all storage key patterns and status transitions must be in place).

**Files:**
- Modify: `services/gateway/app/routers/studies.py`
- Modify: `services/gateway/pyproject.toml` (add `stream-zip>=0.0.71`)
- Test: `services/gateway/tests/test_studies.py`

**Approach:**

*GET /studies/{alias_id}/anonymised → streaming ZIP (replaces current single-file stream):*
- After ownership check, call `minio_client.list_objects("anonymised", prefix=f"{org_id}/{alias_id}/")`.
- Build a `stream_zip()` iterable where each member is `(filename, mtime, perms, ZIP_64, _minio_chunks_generator(key))`.
- Return `StreamingResponse(stream_zip(members), media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="study_{alias_id}.zip"', "X-Accel-Buffering": "no"})`.
- `_mark_delivered` BackgroundTask fires after the ASGI response is sent (existing pattern, unchanged).

*POST /studies/{alias_id}/deliver (new endpoint):*
- Request body: `{"destination_ae": str, "destination_host": str, "destination_port": int}`.
- Validate `status in {anonymised, delivered}` (allow re-delivery).
- Push to `deliver_jobs` queue: `{"org_id", "alias_id", "destination_ae", "destination_host", "destination_port", "actor"}`.
- Return 202 with `{"message": "delivery queued"}`.

*POST /studies/{alias_id}/restore → ZIP upload (replaces current single-file upload):*
- Accept `file: UploadFile`, validate `content_type == "application/zip"` (or `application/octet-stream` as fallback).
- Get file size: `file.file.seek(0, 2); size = file.file.tell(); file.file.seek(0)` — use the underlying `SpooledTemporaryFile` directly; `UploadFile.seek()` does not accept a second argument.
- Write to `processed/{org_id}/{alias_id}/restore.zip` via `minio_client.put_object("processed", key, file.file, length=size)` — no `await file.read()`.
- Set status to `restoring` (conditional UPDATE WHERE status IN {anonymised, delivered}).
- Push to `restore_jobs`: `{"org_id", "alias_id", "zip_s3_key": key, "actor"}`.
- Return 202.

*GET /studies and GET /studies/{alias_id}:*
- Include `files_received` in both list and detail response shapes — this is a forward-facing field clients can use to see how many files arrived.

**Patterns to follow:**
- Existing `download_anonymised` endpoint in `studies.py` for ownership check and BackgroundTask pattern
- Existing `upload_restore` endpoint for status guard pattern
- Existing `_mark_delivered` pattern for status advance after streaming

**Test scenarios:**
- Happy path: `GET /studies/{id}/anonymised` returns `Content-Type: application/zip`, `Content-Disposition: attachment; filename="study_{id}.zip"`.
- Happy path: ZIP response body is a valid ZIP containing all anonymised files (test with a study that has 2 files in MinIO).
- Happy path: `POST /studies/{id}/deliver` with valid body returns 202 and pushes to `deliver_jobs`.
- Happy path: `POST /studies/{id}/deliver` when status is `delivered` returns 202 (re-delivery allowed).
- Error path: `POST /studies/{id}/deliver` when status is `receiving` → 409.
- Happy path: `POST /studies/{id}/restore` with a valid ZIP → 202, `restore.zip` in MinIO, study status advances to `restoring`.
- Edge case: `POST /studies/{id}/restore` with `status=restoring` → 409 (already in progress).
- Edge case: `list_objects` returns empty (no anonymised files yet) → 404.
- Error path: MinIO error during ZIP restore upload → 502.
- Happy path: `GET /studies` response includes `files_received` field.
- Integration: Full round-trip — ZIP download returns a file that can be unzipped to reveal valid .dcm files.

**Verification:**
- `GET /studies/{id}/anonymised` streams a ZIP with no buffering spike (monitor memory during test with 10 files).
- `POST /studies/{id}/deliver` → deliver worker in `dicom_scp` receives the job and pushes files to the PACS simulator.
- `POST /studies/{id}/restore` → restore engine processes the uploaded ZIP and study reaches `restored`.

---

## System-Wide Impact

- **MinIO key breaking change:** All existing objects in `originals` and `anonymised` buckets use flat keys (`{org_id}/{study_uid}.dcm`, `{org_id}/{alias_id}.dcm`). After deployment, new studies use prefix-based keys. Old studies processed before deployment cannot be re-downloaded via the new ZIP endpoint without a data migration. For demo scope: `make demo-reset` (`docker compose down -v`) before demo runs; document this in `docs/demo/DEMO_RUNBOOK.md`.
- **`anon_jobs` payload schema change:** In-flight jobs at deploy time use the old `{"s3_key": "..."}` payload. The new anon engine will fail to find `study_uid` in these jobs. Mitigation: drain queue before deploying (see `make pre-deploy-drain-check` in Risks section).
- **`restore_jobs` payload schema change:** Same issue. The restore engine must handle both `zip_s3_key` (new) and `s3_key` (old single-file) job shapes during the transition. Use `payload.get("zip_s3_key")` with explicit dispatch — if `zip_s3_key` is absent and `s3_key` is present, the job is from the old single-file era (pre-this-refactor); log and skip with a warning. This backward-compat dispatch is required only for the transition window.
- **`StudyStatus.received`:** Existing tests and code that write `status='received'` as the initial state must be updated to write `status='receiving'` instead. The old `received` state is now the post-completion state (study fully received, queued for anon).
- **Gateway `_mark_delivered` fires on ASGI send, not on client fully receiving:** Partial downloads still advance to `delivered`. Acceptable for demo scope — document in runbook.
- **Concurrent C-STORE handlers share `_assoc_registry`:** Handlers for different associations run in different OS threads concurrently; `threading.Lock` in Unit 2 is critical. Additionally: `db_factory()` must produce a fresh psycopg2 connection per call in all three threads (SCP handler, timer, deliver consumer) — the existing pattern already enforces this but the implementing agent must not refactor `db_factory` into a shared connection. `minio.Minio` (connection pool) is thread-safe and shared across all three threads. `redis.Redis` (connection pool, `decode_responses=True`) is thread-safe and shared — `decode_responses` must be set consistently or bytes/string mismatches will corrupt job payloads silently.
- **`cursor.rowcount` must be checked on every conditional UPDATE:** The at-most-once R6 guard and all status transitions depend on checking that the conditional UPDATE affected exactly 1 row. Any code that performs a status transition without checking `cursor.rowcount` is incorrect — this includes the EVT_RELEASED handler, the timer loop, and the anon engine.
- **Fragmented ingest orphan files:** Files arriving in a second C-STORE association after the first EVT_RELEASED fires are stored in the `originals` bucket but never processed. This is a known demo-scope limitation. The discrepancy is detectable by comparing `files_received` in the DB against `len(list_objects("originals", prefix=...))`. The runbook must document this.
- **`dicom_scp` service becomes multi-role:** SCP server + timer loop + deliver consumer run concurrently. The deliver consumer's socket I/O releases the GIL, so it does not block the SCP's ability to accept new associations. This is an explicit demo-scope trade-off — a pynetdicom bug in the deliver path cannot be restarted independently of the SCP.
- **Unchanged invariants:** The `alias_id` exposure model is unchanged — the gateway never returns `study_instance_uid` to clients. The `alias_study_uid` is stored in the DB for internal routing but is never returned in API responses.

## Risks & Dependencies

| Risk | Mitigation |
|------|------------|
| `_assoc_registry` memory leak if EVT_RELEASED/EVT_ABORTED never fires | Timer fallback queues the study after 5 min regardless. Add a registry cleanup pass in the timer loop: pop entries for associations where `id(assoc)` has been garbage-collected (check via `gc` module or a weak-reference registry). |
| Anon engine processes only files from association 1 when association 2 arrives concurrently | Known demo-scope limitation. Files arriving in a second association after the first EVT_RELEASED fires are stored in MinIO originals but never anonymised — no error is surfaced. Detectable by comparing `files_received` in DB against actual object count under the originals prefix. Document in runbook. |
| Study stuck in `received` with no anon job (process crashed between DB UPDATE and Redis RPUSH) | Timer's `WHERE status='receiving'` guard misses this. Anon engine's periodic orphan scan must also cover `WHERE status='received' AND updated_at < now() - INTERVAL '5 minutes'` with no matching entry in `anon_jobs` or `anon_jobs_processing` — re-queue these. |
| EVT_RELEASED handler DB call fails (e.g., connection pool exhausted) | Study stays in `receiving`. The 5-minute timer is the only recovery path. `last_file_received_at` must already be committed (from the C-STORE handler's upsert) for the timer to find the study — confirm this happens before EVT_RELEASED fires. |
| Large ZIP download blocks nginx upstream buffer | Set `X-Accel-Buffering: no` response header and `proxy_buffering off` in nginx location. |
| `client_max_body_size` rejects ZIP restore uploads >1 MB | Set `client_max_body_size 600m` in nginx config or document as a known limitation. |
| Deliver worker blocked indefinitely on unreachable PACS | Set explicit TCP connect timeout via pynetdicom `network_timeout` parameter. Failed jobs remain in `deliver_jobs_processing` and require manual re-queue (acceptable for demo). Worker must NOT enter an infinite retry loop — log the failure, remove the job from the processing list, and continue. |
| In-flight jobs with old payload format at deploy time | Pre-deploy drain procedure: (1) stop PACS simulator or block port 11112; (2) verify `LLEN anon_jobs == 0` AND `LLEN anon_jobs_processing == 0`; (3) deploy new images; (4) resume. Add a `make pre-deploy-drain-check` target that prints queue lengths and exits non-zero if either is >0. |
| `alias_study_uid` DB column missing when anon engine is deployed first | Hard ordering constraint: run migration SQL (Unit 1) and verify the column exists before starting any new anon engine container. Deploying out of order causes a PostgreSQL `UndefinedColumn` error (42703) on every job, leaving studies stuck in `anonymising`. Correct deploy order: migrate DB → deploy anon_engine → deploy dicom_scp. |
| `redis.Redis` client shared across SCP handler, timer, and deliver consumer threads | The `ConnectionPool` is thread-safe but `decode_responses` must be set consistently on all callers that share the same client instance — a mismatch produces silent string/bytes corruption, not an exception. Confirm a single `Redis(connection_pool=pool, decode_responses=True)` instance is shared. |
| Deliver-in-dicom_scp: process isolation trade-off | A pynetdicom bug or memory growth in the deliver consumer cannot be restarted independently of the SCP. This is an explicit demo-scope trade-off, not a permanent design decision. The deliver consumer's socket I/O releases the GIL, so it does not block the SCP from accepting new associations. |
| Restore ZIP with partial corruption | Partial restore: some files succeed, study still marked `restored`. Acceptable for demo. |
| `stream-zip` not yet in `gateway` dependencies | Add `stream-zip>=0.0.71` to `services/gateway/pyproject.toml`, run `uv lock` from the workspace root to update `uv.lock`, and commit both files. |
| Old schema `01_schema.sql` diverges from migration `001_study_level_processing.sql` | Keep both in sync. Migration file is authoritative for upgrades; `01_schema.sql` for fresh installs. |
| **SSRF: `POST /deliver` destination_host is user-controlled** | Demo-scope accepted risk. Any authenticated user can make the server open a TCP connection to an arbitrary host/port. Do not expose port 3001 (gateway) to untrusted networks. Add `# SECURITY: SSRF risk — destination_host/port are user-controlled` comment in the deliver endpoint. In production, restrict to a PACS destination allowlist. |
| **Unauthenticated C-STORE ingest on port 11112** | Demo-scope accepted risk. Any host that can reach port 11112 can send files to the system. Mitigated in production by network isolation (Docker bridge / firewall). The AE title check (`_DICOM_UID_RE` validation) is the only guard. Document in `DEMO_RUNBOOK.md` — do not expose port 11112 to untrusted networks. |

## Documentation / Operational Notes

- Update `docs/demo/DEMO_RUNBOOK.md`: add note about `make demo-reset` before demo runs (clears old flat-key MinIO objects and queue payloads).
- Add a known-limitation note: fragmented multi-association sends are processed with files available at anon-engine execution time only.
- The `POST /studies/{alias_id}/deliver` endpoint requires the remote PACS to be reachable from the host running `dicom_scp`. Firewall / Docker network configuration may be needed.
- The `dicom_scp` service now requires access to both the MinIO `anonymised` bucket (for deliver) and `processed` bucket (for restore C-STORE ingest), in addition to `originals`. Verify IAM / MinIO policy if policies are locked down.

## Sources & References

- **Origin document:** [docs/brainstorms/2026-04-02-001-study-level-processing-requirements.md](docs/brainstorms/2026-04-02-001-study-level-processing-requirements.md)
- Related code: `services/dicom_scp/dicom_scp/handler.py`, `services/anon_engine/anon_engine/main.py`, `services/restore_engine/restore_engine/restore.py`, `services/gateway/app/routers/studies.py`
- pynetdicom EVT_RELEASED / EVT_ABORTED: `pynetdicom._handlers.py`, `pynetdicom/association.py`
- pynetdicom C-STORE SCU pattern: `services/pacs_simulator/app/queue.py::_send_dicom`
- Background daemon thread pattern: `services/pacs_simulator/app/queue.py`
- stream-zip: https://github.com/uktrade/stream-zip
- FastAPI UploadFile + MinIO streaming: `file.file` → `put_object` pattern (no `await file.read()`)
- Institutional: `docs/solutions/test-failures/uv-workspace-pytest-fastapi-asgi-lifespan-2026-03-31.md` — lifespan + TestClient warning
- Institutional: `docs/solutions/build-errors/docker-compose-healthcheck-postgres-minio-2026-03-31.md` — MinIO curl-only healthcheck
