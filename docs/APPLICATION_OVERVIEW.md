# RadiantShield — Application Overview

## What It Does

RadiantShield is a **DICOM anonymisation platform** for medical imaging. Hospitals send DICOM files (CT scans, X-rays, MRIs) to this platform. The platform strips all patient-identifying information (PHI), stores the clean files, and can optionally send them back to a destination PACS system.

---

## 1. Authentication

### `POST /auth/token`

Everything starts here. The system has two hardcoded demo users:

| Username | Role | Org |
|---|---|---|
| `admin` | admin | demo-org |
| `readonly` | readonly | demo-org |

**Flow:**
```
Client → POST /auth/token (form: username + password)
       → Auth Service validates Argon2 password hash
       → Returns JWT (HS256, expires in 60 min)
```

The JWT payload contains:
```json
{ "sub": "admin", "org_id": "demo-org", "role": "admin", "exp": "..." }
```

All subsequent API calls go to the **Gateway** with `Authorization: Bearer <token>`. The gateway verifies the JWT signature itself (it shares the secret with auth) — it does not call the auth service on every request. Auth is used only to **issue tokens**.

---

## 2. Receiving DICOM Files (DICOM SCP)

### Port `11112` — DICOM C-STORE protocol (not HTTP)

This is the entry point for actual DICOM data. A PACS system or `storescu` CLI sends files using the DICOM network protocol.

**Per file received (`handle_store`):**

```
1. Receive raw DICOM bytes from the C-STORE event
2. Validate file size (reject if > configured max MB)
3. Extract + validate StudyInstanceUID — reject if contains /, .., unicode, etc.
4. Extract SOPInstanceUID (one per file/image)
5. Write raw bytes to MinIO:
       originals/{org_id}/{study_instance_uid}/{sop_instance_uid}.dcm
6. Upsert the studies row in PostgreSQL:
       INSERT ... ON CONFLICT → update files_received count, updated_at
       status = 'receiving' on first file
7. Track association: assoc_registry[association_id].add(study_uid)
```

**When an association closes (`EVT_RELEASED`):**
```
1. For each study_uid in this association:
       UPDATE studies SET status = 'received'
       RPUSH anon_jobs → { org_id, study_uid }
```

The system waits until the sending PACS says "I'm done" before starting anonymisation — it processes at the **study level**, not per-file.

---

## 3. Anonymisation Engine (Worker)

### No HTTP port — pure queue worker

Runs a tight loop using Redis `BLMOVE`:

```
BLMOVE anon_jobs → anon_jobs_processing (atomic)
```

The job stays in `anon_jobs_processing` until fully complete. If the process crashes, the job stays there and gets re-queued on next startup (orphan recovery).

**Per job (`_process_job`):**

```
1. UPDATE studies SET status = 'anonymising' (only if currently 'received')
   → publish webhook: status = anonymising

2. List all files under originals/{org_id}/{study_uid}/ in MinIO

3. For each file:
   a. Download raw DICOM bytes from MinIO
   b. Call anonymise() → strips PHI tags, generates new UIDs
   c. Compute SHA-256 of original + anonymised bytes
   d. Write to MinIO: anonymised/{org_id}/{alias_id}/{anon_sop_uid}.dcm

4. Compute manifest SHA-256 (hash over all (sop_uid, file_sha256) pairs)

5. Store encrypted PHI in Secure Ledger (HTTP POST to port 8004)

6. UPDATE studies:
       status = 'anonymised'
       alias_id = <new UUID>           ← safe public identifier
       alias_study_uid = <new DICOM UID>
       sha256_original + sha256_anonymised = manifest hashes
   → publish webhook: status = anonymised

7. Check auto-send config → optionally RPUSH deliver_jobs

8. LREM anon_jobs_processing (remove job — uses original raw bytes, not re-serialised)
```

**What `anonymise()` does:**
- Walks all DICOM tags with a callback that deletes PHI fields (patient name, DOB, address, etc.)
- Calls `ds.remove_private_tags()` to strip vendor private blocks
- Embeds the `alias_id` in a new private block (so the alias survives in the file)
- Generates a new `SOPInstanceUID` per file, a shared new `StudyInstanceUID` for all files

---

## 4. Secure Ledger (PHI Store)

### Internal service, port `8004`

Stores the original PHI encrypted with AES-256-GCM, keyed by `alias_id`.

```
POST /internal/phi
  { alias_id, org_id, phi_payload: { PatientName, PatientID, PatientBirthDate, ... } }
  → encrypt with org-specific key (LEDGER_ORG_KEY_<ORG_ID_UPPER> env var)
  → INSERT into alias_mappings (alias_id, org_id, encrypted_phi)

GET /internal/phi/{alias_id}
  → fetch + AES-256-GCM decrypt
  → return plain PHI dict
```

The encryption key is per-org and loaded from an environment variable at startup. The PostgreSQL `pgcrypto` extension is also available for DB-level operations.

---

## 5. REST API (Gateway)

### External service, port `8000`

The only externally accessible HTTP service. All requests require a valid JWT.

### Endpoints

#### `GET /studies`
```
Query params: page (default 1), limit (default 20), status (optional filter)
Returns: list of studies with alias_id, status, files_received, timestamps
NOTE: study_instance_uid is NEVER returned — only alias_id
```

#### `GET /studies/{alias_id}`
```
Returns: alias_id, status, files_received, sha256_anonymised, sha256_restored, timestamps
Returns 404 for wrong org (prevents existence disclosure)
```

#### `GET /studies/{alias_id}/anonymised`
```
Streams all anonymised DICOM files as a ZIP archive (no memory buffering)
After streaming completes → background task marks status = 'delivered'
Re-downloads allowed (idempotent status update)
```

#### `POST /studies/{alias_id}/deliver`
```
Body: { destination_ae, destination_host, destination_port }
Validates study is in 'anonymised' or 'delivered' status
RPUSH deliver_jobs → { org_id, alias_id, destination_ae, destination_host, destination_port }
Returns 202 Accepted
```

#### `POST /studies/{alias_id}/restore`
```
Body: multipart ZIP file upload
Validates status is 'anonymised' or 'delivered'
1. Write ZIP to MinIO: processed/{org_id}/{alias_id}/restore.zip
2. UPDATE studies SET status = 'restoring'
3. RPUSH restore_jobs
Returns 202 Accepted
```

#### `POST /auth/token` (proxied)
```
Gateway proxies this to the Auth service on the internal backend network
Clients only talk to port 8000
```

### Error Response Format

All errors follow a consistent structure:
```json
{
  "error": {
    "code": "snake_case_code",
    "message": "Human readable message"
  }
}
```

---

## 6. Deliver Worker (inside DICOM SCP)

A background daemon thread inside the `dicom_scp` process drains `deliver_jobs`:

```
BLMOVE deliver_jobs → deliver_jobs_processing

For each job:
1. List files under anonymised/{org_id}/{alias_id}/ in MinIO
2. For each file: C-STORE push to destination PACS (destination_ae, host, port)
3. UPDATE studies SET status = 'delivered'
4. Publish webhook
5. LREM deliver_jobs_processing
```

---

## 7. Restore Engine (Worker)

Mirrors the Anon Engine but in reverse:

```
BLMOVE restore_jobs → restore_jobs_processing

For each job:
1. Download ZIP from MinIO: processed/{org_id}/{alias_id}/restore.zip
2. GET original PHI from Secure Ledger (decrypts AES-256-GCM)
3. For each DICOM file in the ZIP:
       Re-inject original PHI tags back into the dataset
       Write restored file back to MinIO
4. Compute manifest SHA-256
5. UPDATE studies SET status = 'restored', sha256_restored = ...
6. Publish webhook
7. LREM restore_jobs_processing
```

---

## 8. Audit Log

### Internal service, port `8005`

Append-only event store. Every significant action emits an audit event:

```
POST /internal/events
  { event_type, org_id, alias_id, actor, outcome, metadata }
  → INSERT into audit_events

GET /internal/events?org_id=...&alias_id=...&limit=...
```

| Event Type | Triggered By |
|---|---|
| `study.anonymised` | Anon Engine on completion |
| `study.downloaded` | Gateway on ZIP download |
| `study.delivered` | Deliver Worker on C-STORE push |
| `study.restored` | Restore Engine on completion |

**PHI guard**: The endpoint accepts `study_instance_uid` in the request body but **deliberately never persists it** to the database.

---

## 9. Webhooks (Event Publishing)

When study status changes, the platform fires an HTTP POST to a configured webhook URL (`PACS_WEBHOOK_URL`, stored in `platform_settings` table, configurable at runtime):

```json
{
  "alias_id": "...",
  "org_id": "...",
  "status": "anonymised",
  "timestamp": "..."
}
```

This is fire-and-forget — all exceptions are swallowed. The PACS Simulator uses this to receive real-time status updates and push them to the browser via SSE.

---

## 10. PACS Simulator (Demo Client)

### Optional service, port `3002`, Flask

Not started by default — requires `--profile pacs_simulator`. It's a browser-based demo UI that:

- Lets you drag-and-drop DICOM files or folders
- Sends them via C-STORE to the DICOM SCP (port 11112)
- Shows real-time status updates via **SSE (Server-Sent Events)** — the simulator receives webhooks from the platform and pushes them to the browser
- Has auto-send configuration (send anonymised files back to the same PACS or a custom destination automatically)
- Has a "Send Back" button to manually trigger delivery

---

## Data Flow Summary

```
[PACS / storescu]
      │ C-STORE (port 11112)
      ▼
[DICOM SCP] ──→ MinIO (originals/) ──→ PostgreSQL (status: receiving → received)
      │ RPUSH anon_jobs
      ▼
[Anon Engine] ──→ MinIO (anonymised/) ──→ Secure Ledger (encrypted PHI)
      │ UPDATE status: anonymised + alias_id assigned
      │ Publish webhook
      ▼ (if auto-send on)
[Deliver Worker] ──→ C-STORE push to destination PACS
      │ UPDATE status: delivered

[Client] ──→ GET /studies/{alias_id}/anonymised ──→ streaming ZIP download
[Client] ──→ POST /studies/{alias_id}/restore (upload ZIP)
      ▼
[Restore Engine] ──→ re-inject PHI ──→ UPDATE status: restored
```

---

## Study Status State Machine

```
receiving → received → anonymising → anonymised → delivered → restoring → restored
```

Defined in `packages/shared/shared/study_status.py`. All status transitions use conditional `UPDATE WHERE status = <expected_predecessor>` — concurrent or duplicate transitions are safe no-ops.

---

## Service Map

| Service | Type | Port | Access |
|---|---|---|---|
| auth | FastAPI | 8001 | Internal only |
| gateway | FastAPI | 8000 | External (public) |
| dicom_scp | pynetdicom + threads | 11112 | External (DICOM) |
| anon_engine | Worker process | 8002 (metrics only) | Internal |
| restore_engine | Worker process | 8003 (metrics only) | Internal |
| secure_ledger | FastAPI | 8004 | Internal only |
| audit_log | FastAPI | 8005 | Internal only |
| dashboard | Next.js 15 | 3001 | External (browser) |
| pacs_simulator | Flask/Gunicorn | 3002 | localhost only (opt-in) |

---

## Storage Layout (MinIO)

| Bucket | Path Pattern | Contents |
|---|---|---|
| `originals` | `{org_id}/{study_uid}/{sop_uid}.dcm` | Raw C-STORE intake files |
| `anonymised` | `{org_id}/{alias_id}/{anon_sop_uid}.dcm` | PHI-stripped DICOM files |
| `processed` | `{org_id}/{alias_id}/restore.zip` | Uploaded ZIP for re-identification |

---

## Queue Names (Valkey / Redis)

| Queue | Purpose |
|---|---|
| `anon_jobs` | Pending anonymisation jobs |
| `anon_jobs_processing` | Jobs currently being processed (crash-safe) |
| `deliver_jobs` | Pending C-STORE push jobs |
| `deliver_jobs_processing` | Deliver jobs in-flight |
| `restore_jobs` | Pending restore jobs |
| `restore_jobs_processing` | Restore jobs in-flight |

All workers use `BLMOVE` (atomic left-pop + right-push) so a job is never lost if the worker crashes mid-processing.

---

## Key Design Principles

| Principle | Implementation |
|---|---|
| PHI never exposed to clients | `study_instance_uid` never returned in API responses; only `alias_id` (UUID) |
| PHI encrypted at rest | AES-256-GCM in Secure Ledger, per-org encryption key |
| Crash-safe job processing | `BLMOVE` — jobs stay in `*_processing` queue until fully complete |
| Idempotent status transitions | All `UPDATE` use `WHERE status = <expected_predecessor>` |
| No memory buffering | ZIP download uses `stream-zip`; MinIO uses 64 KiB chunk generators |
| No ORM | Raw `asyncpg` (FastAPI services) and `psycopg2` (workers) |
| Audit trail | Every state-changing action writes to the append-only audit log |
| Orphan recovery | Workers scan `*_processing` queues on startup and re-queue interrupted jobs |
