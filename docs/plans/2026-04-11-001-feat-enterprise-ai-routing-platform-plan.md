---
title: "feat: Enterprise AI Routing & Anonymization Platform"
type: feat
status: active
date: 2026-04-11
origin: docs/brainstorms/2026-04-11-001-enterprise-ai-routing-platform-requirements.md
---

# feat: Enterprise AI Routing & Anonymization Platform

## Overview

Evolve the DICOM anonymization platform from a demo/MVP into a sellable on-premise product for hospitals. The core capability: hospital admins configure routing rules and AI vendor destinations via the dashboard, studies are automatically anonymized with vendor-specific profiles and forwarded, AI results return via webhook, get re-identified with original patient data, and are pushed back to the hospital PACS.

## Problem Frame

Hospitals need to send medical imaging studies to third-party AI vendors (lung nodule detection, stroke scoring, tumor segmentation) without exposing PHI. The current platform handles anonymization and restore but lacks outbound routing, the AI result return loop, configurable anonymization profiles, and compliance features needed for enterprise sales. (see origin: docs/brainstorms/2026-04-11-001-enterprise-ai-routing-platform-requirements.md)

## Requirements Trace

**Routing Engine:** R1-R6 (declarative tag matching with AND logic, priority ordering, dashboard UI, structured data storage)
**Anonymization Profiles:** R7-R11 (PS3.15 options, per-tag actions, 3 presets, compliance tags)
**Egress:** R12-R16a (DICOMweb STOW-RS, REST API, C-STORE SCU, encrypted credentials, SSRF prevention, retry/failure handling)
**AI Return Loop:** R17-R22 (webhook P0, C-STORE P1, polling P2; normalizer P0-P2; re-identification; PACS delivery)
**State Machine:** R22a-R22b (new statuses, timeout/overdue detection)
**Access Control:** R22c (admin/readonly RBAC for new operations)
**PHI Detection:** R23-R26 (modality flagging, pending_review, approval queue)
**Compliance:** R27-R31 (PS3.15 validation, audit entries, data retention, audit filtering)
**Dashboard:** R31a-R36 (navigation group, 5 new sections, study detail enhancement)

## Scope Boundaries

- **In scope:** Everything in Phase 1 (MVP) below. Phase 2-3 items are noted as follow-ups
- **Not in scope:** Cloud control plane, ABDM, ML pixel de-identification, OR logic in routing rules, HL7/FHIR, Kubernetes, SSO/LDAP (see origin for full list)
- **Deferred to Phase 2:** C-STORE return channel, PDF normalizer wrapping, data retention auto-delete engine
- **Deferred to Phase 3:** Polling return channel, image/JSON normalizer wrapping

## Context & Research

### Relevant Code and Patterns

| Pattern | Location | Relevance |
|---------|----------|-----------|
| App factory (FastAPI) | All FastAPI services (`create_app()`) | New gateway endpoints, result_engine if HTTP-based |
| BLMOVE worker loop | `anon_engine/main.py`, `restore_engine/main.py`, `dicom_scp/deliver.py` | forward_engine, result_engine |
| Status transition guard | `UPDATE SET status=$new WHERE status=$expected` pattern across all workers | All new status transitions |
| Encrypted PHI storage | `shared/crypto.py` + `secure_ledger/` | AI vendor credential encryption |
| Job payload (JSON in Valkey) | `anon_engine/main.py` lines 66-69, `deliver.py` | forward_jobs, reidentify_jobs payloads |
| `_maybe_enqueue_deliver()` | `anon_engine/main.py` | Integration point for routing rule evaluation |
| `anonymise()` | `anon_engine/anonymise.py` | Core function to rewrite for profile support |
| C-STORE handler | `dicom_scp/handler.py` | DICOM tag extraction during ingestion |
| Restore/re-identification | `restore_engine/restore.py` | Pattern for tag morphing in AI result re-identification |
| Dashboard sidebar | `dashboard/src/app/(protected)/layout.tsx` | Navigation group extension |
| Gateway dependencies | `gateway/app/dependencies.py` | Auth guards (`get_current_user`, `require_admin`) |

### Institutional Learnings

- **pytest conftest pattern:** Every new service needs `conftest.py` with `sys.path.insert`. Prometheus `instrumentator.expose()` must be in `create_app()`, not lifespan (from `docs/solutions/test-failures/`)
- **LREM raw bytes:** Never re-serialize job payloads before LREM. JSON key ordering changes cause 0 matches (from CLAUDE.md)
- **Webhooks pattern:** Use HTTP webhooks for fire-and-forget events, BLMOVE queues for persistent job distribution. Don't conflate them (from `docs/solutions/integration-issues/`)
- **Docker healthchecks:** Use `$$POSTGRES_USER` not host env var names. Use `curl -f` for MinIO (from `docs/solutions/build-errors/`)

## Key Technical Decisions

- **Routing evaluation in anon engine:** The anon engine reads original DICOM tags from pre-stored study metadata (not re-reading from MinIO). DICOM tags are extracted and stored during C-STORE ingestion. This makes tags queryable for dashboard display and avoids MinIO reads in the hot path

- **New `forward_engine` service:** A separate worker service consuming `forward_jobs` queue. Handles DICOMweb STOW-RS, REST API, and C-STORE SCU egress. Lives on storage + frontend networks (needs MinIO + outbound HTTPS). Separate from the existing deliver worker which continues handling auto-send

- **New `result_engine` service:** A separate worker consuming `reidentify_jobs` queue. Reads AI results from MinIO, re-identifies via Secure Ledger, pushes to hospital PACS via C-STORE SCU. Mirrors the `restore_engine` pattern

- **Webhook endpoint on gateway:** The webhook lives on the existing gateway (port 8000) with per-destination auth (HMAC/bearer token). Avoids a new service; gateway already bridges frontend/backend networks. The endpoint stores results in MinIO and enqueues `reidentify_jobs`

- **Profile storage as JSON:** Anonymization profiles stored as a `tag_actions JSONB` column in a new `anon_profiles` table. Contains a dict of DICOM tag → action mappings. Three presets seeded by the migration script

- **Routing rules take precedence over auto-send:** If a routing rule matches, `_maybe_enqueue_deliver()` is skipped. Auto-send only fires for studies that match no routing rules

- **"Overdue" is a query, not a status:** Studies with `status = 'forwarded' AND updated_at < now() - result_timeout_interval` are surfaced as overdue in the dashboard. No additional state needed

- **Re-identified files not persisted:** AI results are re-identified in memory and pushed directly to PACS via C-STORE SCU. No persistent re-identified files in MinIO (mirrors restore pattern). Failed PACS delivery retries the entire operation

- **AccessionNumber capture:** The Secure Ledger PHI extraction must be extended to capture AccessionNumber (0008,0050) which R20 requires for tag morphing but the current `_PHI_TAGS` doesn't include

## Open Questions

### Resolved During Planning

- **Where does routing eval happen?** In the anon engine, after loading the DICOM file but before anonymizing. Tags are pre-stored during C-STORE ingestion so the anon engine can match without re-reading DICOM headers
- **Where does the webhook endpoint live?** On the gateway. Per-destination auth (HMAC/bearer) isolates it from the JWT-based admin auth
- **What's the terminal state for AI routing?** `ai_completed`, paralleling `restored`. The `is_terminal` property updated to include both
- **Can a study go to multiple vendors?** No. First matching rule wins (R4). Single destination per study
- **What happens when auto-send and routing both apply?** Routing rules take precedence. Auto-send fires only for unmatched studies
- **Is "overdue" a status?** No. Dashboard query on `forwarded` + elapsed time
- **How does pending_review work?** Study is anonymized first, then flagged before forwarding if modality is US/SC/NM. The hold is on forwarding, not anonymization

### Deferred to Implementation

- Which DICOMweb STOW-RS client library to use (`dicomweb-client` vs `requests`-based)
- Whether pynetdicom supports multiple AE Titles on one SCP instance (needed for Phase 2 C-STORE return)
- Exact pydicom APIs for DICOM Encapsulated PDF and Secondary Capture creation (Phase 2-3)
- Whether Burned In Annotation tag (0028,0301) is reliably populated across modalities

## High-Level Technical Design

> *This illustrates the intended approach and is directional guidance for review, not implementation specification.*

### Extended Study Status State Machine

```mermaid
stateDiagram-v2
    [*] --> receiving
    receiving --> received
    
    %% Existing linear path (no routing rule match)
    received --> anonymising
    anonymising --> anonymised
    anonymised --> delivered: auto-send
    delivered --> restoring
    restoring --> restored
    
    %% AI routing branch
    anonymised --> pending_review: US/SC/NM modality
    anonymised --> forwarding: non-flagged modality
    pending_review --> forwarding: admin approves
    pending_review --> blocked: admin rejects
    forwarding --> forwarded: egress success
    forwarding --> forwarding_failed: retries exhausted
    forwarded --> results_received: AI result arrived
    results_received --> reidentifying
    reidentifying --> ai_completed: PACS delivery success
    reidentifying --> forwarding_failed: re-ID or PACS failure
```

### Data Flow (AI Routing Happy Path)

```
PACS → [C-STORE SCP] → MinIO originals/ + studies row (with DICOM tags)
                              ↓ anon_jobs
        [Anon Engine] → evaluate routing rules (using stored tags)
                      → anonymise with matched profile
                      → store in MinIO anonymised/
                      → store PHI in Secure Ledger (including AccessionNumber)
                      → check modality → if US/SC/NM: status=pending_review
                                        → else: enqueue forward_jobs, status=forwarding
                              ↓ forward_jobs
        [Forward Engine] → read from MinIO anonymised/
                         → send via DICOMweb/REST/C-STORE to AI vendor
                         → status=forwarded (or forwarding_failed after retries)

AI Vendor → [Gateway webhook] → auth check → store result in MinIO
                               → enqueue reidentify_jobs
                              ↓ reidentify_jobs
        [Result Engine] → read AI result from MinIO
                        → lookup PHI from Secure Ledger
                        → re-inject patient tags (tag morphing)
                        → C-STORE to hospital PACS
                        → status=ai_completed
```

### New Database Tables

```
ai_destinations (
    id SERIAL PK,
    org_id TEXT NOT NULL,
    name TEXT NOT NULL,
    protocol TEXT NOT NULL CHECK (protocol IN ('dicomweb', 'rest', 'cstore')),
    endpoint_url TEXT,
    ae_title TEXT, host TEXT, port INT,
    encrypted_credentials BYTEA,
    credentials_nonce BYTEA,
    retry_max INT DEFAULT 3,
    retry_backoff_seconds INT DEFAULT 30,
    result_timeout_hours INT DEFAULT 24,
    return_method TEXT CHECK (return_method IN ('webhook', 'dicom_cstore', 'poll', 'none')),
    expected_result_format TEXT DEFAULT 'auto-detect',
    webhook_secret_encrypted BYTEA,
    webhook_secret_nonce BYTEA,
    tls_required BOOLEAN DEFAULT TRUE,
    enabled BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMPTZ DEFAULT now(),
    updated_at TIMESTAMPTZ DEFAULT now()
)

routing_rules (
    id SERIAL PK,
    org_id TEXT NOT NULL,
    name TEXT NOT NULL,
    priority INT NOT NULL,
    destination_id INT REFERENCES ai_destinations(id),
    profile_id INT REFERENCES anon_profiles(id),
    conditions JSONB NOT NULL,  -- [{"tag": "Modality", "value": "CT"}, ...]
    enabled BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMPTZ DEFAULT now(),
    updated_at TIMESTAMPTZ DEFAULT now(),
    UNIQUE(org_id, priority)
)

anon_profiles (
    id SERIAL PK,
    org_id TEXT,  -- NULL for built-in presets
    name TEXT NOT NULL,
    description TEXT,
    base_profile TEXT CHECK (base_profile IN ('strict', 'ai_friendly', 'research')),
    tag_actions JSONB NOT NULL,  -- {"00100010": "remove", "00100040": "keep", ...}
    is_preset BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMPTZ DEFAULT now(),
    updated_at TIMESTAMPTZ DEFAULT now()
)
```

## Implementation Units

### Phase 1: Foundation

- [ ] **Unit 1: Database Schema, State Machine & Shared Types**

**Goal:** Create the database tables, extend the study status enum, add queue names, and write the migration script that enables all subsequent units.

**Requirements:** R22a (state machine), R6 (structured data), R16 (encrypted credentials)

**Dependencies:** None — this is the foundation

**Files:**
- Create: `infra/postgres/ledger/migrations/004_ai_routing_tables.sql`
- Modify: `packages/shared/shared/study_status.py`
- Modify: `packages/shared/shared/queue_names.py`
- Modify: `infra/postgres/ledger/init/01_schema.sql` (add new tables + update CHECK constraint for fresh installs)
- Modify: `docker-compose.yml` (add `results` bucket to minio-init)
- Test: `packages/shared/tests/test_study_status.py`

**Approach:**
- Migration script creates `ai_destinations`, `routing_rules`, `anon_profiles` tables and seeds 3 preset profiles
- ALTER the studies CHECK constraint to add: `pending_review`, `blocked`, `forwarding`, `forwarded`, `results_received`, `reidentifying`, `ai_completed`, `forwarding_failed`
- Add columns to `studies`: `modality TEXT`, `body_part_examined TEXT`, `study_description TEXT`, `referring_physician TEXT`, `institution_name TEXT`, `matched_rule_id INT`, `matched_destination_id INT`
- Add queue constants: `FORWARD_JOBS`, `FORWARD_JOBS_PROCESSING`, `REIDENTIFY_JOBS`, `REIDENTIFY_JOBS_PROCESSING`
- Update `StudyStatus` enum with new values; update `is_terminal` to include `ai_completed`, `blocked`, and `forwarding_failed`
- Add MinIO `results` bucket creation to minio-init entrypoint (`mc mb --ignore-existing local/results`) for AI result storage

**Patterns to follow:**
- Existing migration scripts in `infra/postgres/ledger/migrations/` (001-003)
- `StudyStatus` enum pattern in `packages/shared/shared/study_status.py`
- Queue name constants pattern in `packages/shared/shared/queue_names.py`

**Test scenarios:**
- Happy path: All new enum values are defined and serialize correctly to string
- Happy path: `is_terminal` returns True for `ai_completed`, `restored`, `blocked`, and `forwarding_failed`; False for all others
- Edge case: New queue name constants are non-overlapping with existing constants

**Verification:**
- `make destroy && make up` creates all tables with correct constraints
- Migration script applies cleanly to existing volumes: `psql -f 004_ai_routing_tables.sql`
- `uv run pytest packages/ -v` passes with new enum tests

---

- [ ] **Unit 2: Profile-Aware Anonymization Engine**

**Goal:** Rewrite the anonymise() function to accept a profile configuration, support per-tag actions (Keep/Remove/Replace/Offset), set DICOM compliance tags, and capture AccessionNumber in PHI extraction.

**Requirements:** R7-R11 (profiles, per-tag actions, presets, compliance tags), R3 (anonymize with profile)

**Dependencies:** Unit 1 (anon_profiles table, study status enum)

**Files:**
- Modify: `services/anon_engine/anon_engine/anonymise.py`
- Modify: `services/anon_engine/anon_engine/main.py`
- Modify: `services/anon_engine/anon_engine/config.py` (if exists, for DB connection to read profiles)
- Create: `services/anon_engine/anon_engine/profiles.py` (profile loading and tag action resolution)
- Test: `services/anon_engine/tests/test_anonymise.py`
- Test: `services/anon_engine/tests/test_profiles.py`

**Approach:**
- New `anonymise()` signature adds a `profile_config: dict` parameter (dict of tag → action)
- Walk-and-process callback: for each tag, look up action in profile_config. Default action is Remove (matching current Strict behavior)
- Tag actions: `remove` (delete), `keep` (skip), `replace` (set dummy value per DICOM VR), `offset` (shift dates by a per-study random offset stored in the job payload)
- After anonymization, set `(0012,0062) = "YES"` and populate `(0012,0064)` with applicable DICOM codes based on which profile options are active
- **AccessionNumber PHI leak fix:** AccessionNumber (0008,0050) is NOT in the current _PHI_TAGS and therefore currently leaks through anonymization. It MUST be added to the Strict profile's removal set. Capture it in extract_phi() via direct access (ds.AccessionNumber) before the walk, then include it in the removal set. Similarly, capture StudyInstanceUID (0020,000D) via direct access before it is replaced in the alias embedding step. Add a regression test verifying AccessionNumber is absent from Strict-anonymized output
- Profile loading: new `profiles.py` reads profile from DB by `profile_id` (passed in job payload). Falls back to "Strict" preset if no profile specified (backward compat for non-routed studies)
- The job payload for `anon_jobs` is extended: `{org_id, study_uid, profile_id?, rule_id?, destination_id?}`

**Patterns to follow:**
- Existing `anonymise()` structure in `anon_engine/anonymise.py`
- `ds.walk()` callback pattern already used for tag deletion
- PHI extraction pattern (`_extract_phi()` or inline dict comprehension)

**Test scenarios:**
- Happy path: Anonymise with "Strict" profile removes all 36 PHI tags + private tags
- Happy path: Anonymise with "AI-Friendly" profile retains PatientAge, PatientSex, PatientSize, PatientWeight
- Happy path: Anonymise with "Research" profile retains safe private tags (odd-group tags not removed)
- Happy path: Date offset applies a consistent shift to all date fields in the study
- Happy path: Patient Identity Removed (0012,0062) is set to "YES" after anonymization
- Happy path: De-identification Method Code Sequence (0012,0064) contains correct codes for active profile options
- Happy path: AccessionNumber is captured in PHI dict before being stripped
- Edge case: Profile with unknown tag action falls back to "remove"
- Edge case: Empty profile config behaves identically to Strict preset
- Error path: Invalid DICOM file returns appropriate error without crashing
- Integration: anonymise() called with profile from DB preset returns expected tag retention

**Verification:**
- `uv run pytest services/anon_engine -v` passes
- Anonymised DICOM files inspected with pydicom show correct tag retention per profile
- Compliance tags (0012,0062, 0012,0064) present with correct values

---

### Phase 2: Routing & Egress

- [ ] **Unit 3: AI Destination Management & Routing Rule Engine**

**Goal:** Implement CRUD for AI destinations and routing rules in the gateway. Extend C-STORE handler to extract and store DICOM tags. Integrate routing rule evaluation into the anon engine.

**Requirements:** R1-R6 (routing), R15-R16 (destinations, credentials, SSRF), R22c (admin RBAC), R32-R34 (dashboard sections — backend only)

**Dependencies:** Unit 1 (tables), Unit 2 (profile-aware anon engine)

**Files:**
- Create: `services/gateway/app/routers/destinations.py`
- Create: `services/gateway/app/routers/routing_rules.py`
- Create: `services/gateway/app/routers/profiles.py`
- Modify: `services/gateway/app/main.py` (include new routers)
- Modify: `services/dicom_scp/dicom_scp/handler.py` (extract DICOM tags during C-STORE)
- Modify: `services/anon_engine/anon_engine/main.py` (routing rule evaluation + forward_jobs enqueue)
- Test: `services/gateway/tests/test_destinations.py`
- Test: `services/gateway/tests/test_routing_rules.py`
- Test: `services/gateway/tests/test_profiles.py`
- Test: `services/anon_engine/tests/test_routing.py`

**Approach:**
- **Destinations CRUD:** Standard gateway router pattern with `Depends(require_admin)`. Credentials encrypted with `shared.crypto.encrypt_phi()` (reuse existing AES-256-GCM pattern). URL validation: reject private IP ranges (RFC 1918, 127/8, 169.254/16, Docker internal DNS patterns). TLS enforcement: reject URLs not starting with `https://` (except for C-STORE protocol which uses AE Title). Readonly users see destinations with credentials masked
- **Routing Rules CRUD:** Priority ordering with unique constraint `(org_id, priority)`. Conditions stored as JSONB array of `{tag, value}` objects with implicit AND. Reorder via PATCH endpoint that swaps priorities. Enable/disable toggle
- **Profiles CRUD:** Clone from preset, customize tag_actions. Presets are read-only (is_preset=true). Admins can create/edit/delete non-preset profiles
- **DICOM Tag Extraction:** In `handler.py` C-STORE callback, extract Modality, BodyPartExamined, StudyDescription, ReferringPhysicianName, InstitutionName from `event.dataset` and include in the studies table upsert. First file sets values; subsequent files in the same study don't overwrite
- **Routing Evaluation:** In `anon_engine/main.py`, after loading the original file and before calling `anonymise()`, query `routing_rules` table ordered by priority. Match study tags against rule conditions (all conditions must match = AND logic). If match: use the matched profile, record `matched_rule_id` and `matched_destination_id` in the studies row. If no match: use Strict preset, no forwarding
- **Forward enqueueing:** After successful anonymization, if a routing rule matched, check modality for PHI flag (US/SC/NM). If flagged: set status `pending_review`. If not flagged: RPUSH `forward_jobs` and set status `forwarding`. Skip `_maybe_enqueue_deliver()` for routed studies
- **Orphan recovery update:** Update `_recover_orphaned_jobs` to include all new post-anonymisation statuses (`pending_review`, `blocked`, `forwarding`, `forwarded`, `results_received`, `reidentifying`, `ai_completed`, `forwarding_failed`) in the "already completed" check to prevent re-queuing of legitimately-processed studies on service restart
- **Connection testing:** `POST /destinations/{id}/test` endpoint that attempts a lightweight connection to the configured endpoint (HTTP HEAD for DICOMweb/REST, C-ECHO for C-STORE)

**Patterns to follow:**
- Gateway router pattern in `services/gateway/app/routers/studies.py`
- `Depends(require_admin)` usage in `services/gateway/app/routers/config.py`
- `_err()` helper for error responses
- C-STORE handler pattern in `dicom_scp/handler.py`
- Conditional status update pattern in workers

**Test scenarios:**
- Happy path: Create destination with API key auth, verify credentials are encrypted in DB
- Happy path: Create routing rule with two AND conditions (Modality=CT, BodyPart=CHEST), verify stored as JSONB
- Happy path: Reorder rules by swapping priorities
- Happy path: Clone "AI-Friendly" preset to create custom profile
- Happy path: C-STORE handler extracts and stores Modality tag in studies row
- Happy path: Anon engine matches a routing rule and uses the correct profile
- Happy path: Anon engine enqueues forward_jobs when rule matches
- Happy path: Anon engine skips forwarding and uses auto-send when no rule matches
- Edge case: Destination URL pointing to private IP range (10.x, 172.16-31.x, 192.168.x) is rejected
- Edge case: HTTP URL (not HTTPS) for DICOMweb/REST destination is rejected
- Edge case: Study with no modality tag stored matches rule on non-modality condition
- Edge case: Disabled rule is skipped during evaluation
- Error path: Connection test to unreachable endpoint returns meaningful error
- Error path: Readonly user attempting to create destination gets 403
- Integration: Full flow from C-STORE ingest → tag stored → anon engine matches rule → forward_jobs enqueued

**Verification:**
- `uv run pytest services/gateway -v` and `uv run pytest services/anon_engine -v` pass
- Gateway endpoints return correct responses for CRUD operations
- End-to-end: DICOM file sent via storescu results in forward_jobs entry with correct destination

---

- [ ] **Unit 4: Multi-Protocol Forward Engine**

**Goal:** New worker service that consumes `forward_jobs`, reads anonymized studies from MinIO, and sends them to AI vendor destinations via DICOMweb STOW-RS, REST API upload, or C-STORE SCU.

**Requirements:** R12-R14 (egress protocols), R15 (destination config), R16a (retry, failure handling), R22a (forwarding/forwarded/forwarding_failed statuses), R28 (audit logging)

**Dependencies:** Unit 1 (queues, statuses), Unit 3 (destinations table, forward_jobs enqueue)

**Files:**
- Create: `services/forward_engine/` (new service directory)
- Create: `services/forward_engine/pyproject.toml`
- Create: `services/forward_engine/Dockerfile`
- Create: `services/forward_engine/forward_engine/__init__.py`
- Create: `services/forward_engine/forward_engine/main.py`
- Create: `services/forward_engine/forward_engine/config.py`
- Create: `services/forward_engine/forward_engine/egress.py` (protocol-specific send functions)
- Create: `services/forward_engine/conftest.py`
- Create: `services/forward_engine/tests/test_egress.py`
- Create: `services/forward_engine/tests/test_main.py`
- Modify: `docker-compose.yml` (add forward-engine service)
- Modify: `pyproject.toml` (add workspace member)

**Approach:**
- Follow the `restore_engine` worker pattern: `__main__` script, psycopg2, BLMOVE loop, orphan recovery, stale scan
- Job payload: `{org_id, alias_id, destination_id}` (NOTE: study_instance_uid intentionally excluded from queue payload per PHI safety rules — forward_engine looks it up from DB if needed)
- On job pickup: load destination config from DB (including decrypted credentials), download anonymized files from MinIO (`anonymised/{org_id}/{alias_id}/`), send via the configured protocol
- **DICOMweb STOW-RS:** HTTPS POST multipart/related with DICOM parts. Use `requests` with retry adapter (avoid adding a heavy DICOMweb client dependency for one endpoint)
- **REST API upload:** HTTPS POST with files as multipart/form-data or ZIP, depending on destination config
- **C-STORE SCU:** pynetdicom `AE` client, same pattern as existing deliver worker
- Retry: on failure, re-enqueue with retry count incremented. After `retry_max` attempts, set status to `forwarding_failed` and log audit event
- Credential decryption: use `shared.crypto.decrypt_phi()` with the org encryption key
- Docker Compose: `python:3.12-slim-bookworm`, networks `storage` (MinIO) + `backend` (DB, Valkey, Secure Ledger) + `frontend` (outbound HTTPS)

**Patterns to follow:**
- `services/restore_engine/` directory structure and worker pattern
- BLMOVE + orphan recovery in `restore_engine/main.py`
- `db_factory()` callable for psycopg2 connections
- C-STORE SCU in `dicom_scp/deliver.py`

**Test scenarios:**
- Happy path: DICOMweb STOW-RS sends multipart/related request with correct Content-Type and receives 200
- Happy path: REST API sends ZIP of DICOM files with API key auth header
- Happy path: C-STORE SCU sends to configured AE Title/host/port
- Happy path: Status transitions forwarding → forwarded on success
- Happy path: Audit event logged with destination name, protocol, success status
- Edge case: Empty study (no files in MinIO) is handled gracefully
- Error path: HTTP 401 from vendor triggers retry
- Error path: Connection timeout triggers retry with backoff
- Error path: Retries exhausted → status forwarding_failed, audit event logged
- Error path: Credential decryption failure (wrong key) is caught and logged
- Integration: Job from forward_jobs → files read from MinIO → HTTP request sent → status updated

**Verification:**
- `uv run pytest services/forward_engine -v` passes
- Docker container starts and connects to Valkey, MinIO, DB
- End-to-end: study anonymized with routing rule → forward_engine sends to mock HTTP endpoint

---

### Phase 3: AI Return Loop

- [ ] **Unit 5: Webhook Result Receiver & Re-identification Engine**

**Goal:** Add webhook endpoint to gateway for receiving AI results. Create result_engine service for re-identification and PACS delivery.

**Requirements:** R17 webhook (P0), R19 normalizer (P0: DICOM pass-through), R20 (re-identification), R21 (PACS delivery), R22 (audit logging), R22a (results_received, reidentifying, ai_completed statuses)

**Dependencies:** Unit 1 (queues, statuses), Unit 3 (destinations table for webhook auth)

**Files:**
- Create: `services/gateway/app/routers/results.py` (webhook endpoint)
- Create: `services/result_engine/` (new service directory)
- Create: `services/result_engine/pyproject.toml`
- Create: `services/result_engine/Dockerfile`
- Create: `services/result_engine/result_engine/__init__.py`
- Create: `services/result_engine/result_engine/main.py`
- Create: `services/result_engine/result_engine/config.py`
- Create: `services/result_engine/result_engine/reidentify.py` (tag morphing logic)
- Create: `services/result_engine/conftest.py`
- Create: `services/result_engine/tests/test_reidentify.py`
- Create: `services/result_engine/tests/test_main.py`
- Modify: `services/gateway/app/main.py` (include results router)
- Modify: `docker-compose.yml` (add result-engine service)
- Modify: `pyproject.toml` (add workspace member)
- Test: `services/gateway/tests/test_results.py`

**Approach:**
- **Webhook endpoint** (`POST /api/v1/results/{alias_id}`): Auth check FIRST — extract the alias_id, attempt to load the matched destination's webhook_secret, verify HMAC-SHA256 signature (or bearer token). Return 401 for both "bad auth" and "unknown alias" to prevent enumeration. Only after auth succeeds: validate alias_id exists in studies table and is in `forwarded` status. Enforce payload size limit (configurable, default 500MB). Store raw result in MinIO `results/{org_id}/{alias_id}/`. Set study status `results_received`. Enqueue `reidentify_jobs`. IMPORTANT: The results router must NOT include `Depends(get_current_user)` — it implements its own HMAC/bearer auth dependency, separate from the JWT-based admin auth
- **Format detection (P0 only):** Check for DICOM preamble (128-byte header + "DICM" magic). If DICOM: store as .dcm. If not DICOM: store raw with original Content-Type metadata. Unknown formats stored and flagged for admin review (extend Review Queue)
- **Result engine** (BLMOVE worker): Read result from MinIO. Query Secure Ledger for original PHI (Patient ID, Patient Name, AccessionNumber, StudyInstanceUID). For DICOM results: re-inject original tags using pydicom (same approach as `restore_engine/restore.py`). For non-DICOM (P0): flag as requiring manual intervention. Set status `reidentifying` during processing, `ai_completed` on success
- **PACS delivery:** C-STORE SCU push to the hospital's PACS. PACS destination read from study's source_ae_title/host/port (send results back to the originating PACS)
- **Audit:** Log each step: result_received, reidentified, delivered_to_pacs (or failure at each step)

**Patterns to follow:**
- `restore_engine/restore.py` for tag morphing (re-inject PHI into DICOM dataset)
- `restore_engine/main.py` for BLMOVE worker pattern
- `dicom_scp/deliver.py` for C-STORE SCU push
- `gateway/app/routers/studies.py` for alias_id lookup and error handling

**Test scenarios:**
- Happy path: Webhook receives DICOM file with valid HMAC → stored in MinIO → reidentify_jobs enqueued → status results_received
- Happy path: Result engine reads DICOM, queries Secure Ledger, re-injects Patient ID/Name/AccessionNumber/StudyUID
- Happy path: Re-identified DICOM pushed to PACS via C-STORE → status ai_completed
- Happy path: Full audit trail: result_received → reidentified → delivered_to_pacs
- Edge case: Webhook with unknown alias_id returns 404
- Edge case: Webhook with invalid HMAC signature returns 401
- Edge case: Payload exceeding size limit returns 413
- Edge case: Non-DICOM result stored raw and flagged for review
- Error path: Secure Ledger entry missing (deleted by retention) → status forwarding_failed, audit logged
- Error path: PACS delivery fails → retry with same re-identification
- Error path: Webhook with no auth header when destination requires HMAC → 401
- Error path: Webhook request without JWT but with valid HMAC succeeds (confirms webhook router is not gated by JWT middleware)
- Error path: Webhook with valid HMAC but alias_id not in `forwarded` status → 409
- Integration: Full loop: webhook POST → MinIO store → reidentify_jobs → Secure Ledger lookup → C-STORE to PACS → status ai_completed

**Verification:**
- `uv run pytest services/gateway -v` and `uv run pytest services/result_engine -v` pass
- End-to-end: POST to webhook endpoint with valid auth → result appears in MinIO → re-identified DICOM has original patient tags → PACS receives the file

---

- [ ] **Unit 6: Burned-In PHI Detection & Review Workflow**

**Goal:** Implement modality-based flagging for US/SC/NM studies, pending_review/blocked status handling, and admin approval/rejection workflow.

**Requirements:** R23-R26 (modality flagging, review hold, approve/reject), R22a (pending_review, blocked statuses)

**Dependencies:** Unit 1 (statuses), Unit 3 (routing integration in anon engine), Unit 4 (forward_engine)

**Files:**
- Create: `services/gateway/app/routers/review.py` (approve/reject endpoints)
- Modify: `services/anon_engine/anon_engine/main.py` (modality check after anonymization)
- Modify: `services/gateway/app/main.py` (include review router)
- Test: `services/gateway/tests/test_review.py`
- Test: `services/anon_engine/tests/test_phi_detection.py`

**Approach:**
- **Modality flagging:** After anonymization in the anon engine, if a routing rule matched AND the study's modality is in `{"US", "SC", "NM"}`, set status to `pending_review` instead of `forwarding`. Do NOT enqueue forward_jobs
- **Approval endpoint:** `POST /review/{alias_id}/approve` (admin only). Changes status from `pending_review` to `forwarding` and enqueues `forward_jobs`
- **Rejection endpoint:** `POST /review/{alias_id}/reject` (admin only). Changes status from `pending_review` to `blocked` (terminal for AI routing path)
- **Review list:** `GET /review` returns studies with status `pending_review`, including modality, matched rule name, and destination name
- Conditional status guard: approve only works from `pending_review`, reject only works from `pending_review`

**Patterns to follow:**
- Status transition guard pattern (`UPDATE WHERE status = 'pending_review'`)
- `Depends(require_admin)` for write endpoints
- `Depends(get_current_user)` for read endpoints (both admin and readonly can view)

**Test scenarios:**
- Happy path: CT study with routing rule match goes directly to forwarding (not flagged)
- Happy path: US study with routing rule match enters pending_review
- Happy path: Admin approves pending_review study → status forwarding, forward_jobs enqueued
- Happy path: Admin rejects pending_review study → status blocked
- Happy path: GET /review returns only pending_review studies with correct metadata
- Edge case: Study with no routing rule match is never flagged (even if US modality)
- Edge case: SC (Secondary Capture) modality correctly flagged
- Error path: Approve on non-pending_review study returns 409
- Error path: Readonly user attempting approve/reject gets 403
- Integration: US study from C-STORE → anonymized → pending_review → admin approves → forward_jobs enqueued

**Verification:**
- `uv run pytest services/gateway -v` and `uv run pytest services/anon_engine -v` pass
- End-to-end: US DICOM sent → study enters pending_review → dashboard shows it in review queue → approve → forwarding begins

---

### Phase 4: Compliance & Dashboard

- [ ] **Unit 7: Compliance, Access Control & Audit**

**Goal:** Implement post-anonymization PS3.15 validation, RBAC enforcement on all new endpoints, and audit log filtering for incident investigation.

**Requirements:** R27 (PS3.15 validation), R22c (RBAC), R28 (audit entries), R29-R30 (retention/erasure), R31 (audit filtering)

**Dependencies:** Unit 2 (anonymization engine), Unit 3 (gateway endpoints), Unit 5 (result engine audit)

**Files:**
- Create: `services/anon_engine/anon_engine/validation.py` (PS3.15 tag presence checker)
- Modify: `services/anon_engine/anon_engine/main.py` (post-anonymization validation)
- Modify: `services/gateway/app/routers/destinations.py` (verify RBAC applied)
- Modify: `services/gateway/app/routers/routing_rules.py` (verify RBAC applied)
- Modify: `services/gateway/app/routers/profiles.py` (verify RBAC applied)
- Modify: `services/audit_log/app/routers/events.py` (add filtered view endpoint)
- Test: `services/anon_engine/tests/test_validation.py`
- Test: `services/gateway/tests/test_rbac.py`

**Approach:**
- **PS3.15 validation:** After anonymization, check that all tags in the Basic Confidentiality Profile's "remove" list are absent. If any remain, block the study from forwarding and set a validation_failed flag. Log an audit event
- **RBAC:** All new CRUD endpoints already use `Depends(require_admin)` (established in Unit 3). This unit verifies coverage and adds readonly access patterns (view destinations with masked credentials, view rules, view profiles)
- **Audit filtering:** New `GET /audit-events/incidents` endpoint that filters for event types: `auth_failed`, `forwarding_failed`, `validation_failed`. Supports time range and event type filtering. Enables manual incident investigation for DPDP/HIPAA response
- **Data retention:** Deferred to Phase 2 (when the deletion engine is built). No schema changes in this unit

**Patterns to follow:**
- Audit event publishing pattern in `shared/event_publisher.py`
- Gateway endpoint patterns with `Depends(require_admin)` and `Depends(get_current_user)`

**Test scenarios:**
- Happy path: Post-anonymization validation passes for correctly anonymized study
- Happy path: Audit events for forwarding include destination name, protocol, profile, outcome
- Happy path: Filtered audit view returns only auth_failed events for the specified time range
- Edge case: Validation catches a PHI tag that was set to "keep" in a custom profile that shouldn't be forwarded externally
- Error path: Readonly user can GET destinations (credentials masked) but cannot POST/PUT/DELETE
- Error path: Readonly user cannot approve/reject in review queue

**Verification:**
- `uv run pytest services/anon_engine -v`, `uv run pytest services/gateway -v`, `uv run pytest services/audit_log -v` pass
- RBAC matrix verified: admin can CRUD, readonly can view only

---

- [ ] **Unit 8: Dashboard - Configuration UI**

**Goal:** Add the "AI Routing" navigation group with AI Destinations, Routing Rules, and Anonymization Profiles pages.

**Requirements:** R31a (navigation group), R32-R34 (AI Destinations, Routing Rules, Anonymization Profiles), R22c (readonly restrictions in UI)

**Dependencies:** Unit 3 (backend CRUD endpoints), Unit 7 (RBAC)

**Files:**
- Modify: `services/dashboard/src/app/(protected)/layout.tsx` (add AI Routing group + Review Queue)
- Create: `services/dashboard/src/app/(protected)/ai-routing/destinations/page.tsx`
- Create: `services/dashboard/src/app/(protected)/ai-routing/routing-rules/page.tsx`
- Create: `services/dashboard/src/app/(protected)/ai-routing/profiles/page.tsx`
- Create: `services/dashboard/src/components/DestinationForm.tsx`
- Create: `services/dashboard/src/components/RuleBuilder.tsx`
- Create: `services/dashboard/src/components/ProfileEditor.tsx`
- Test: `services/dashboard/src/__tests__/DestinationForm.test.tsx`
- Test: `services/dashboard/src/__tests__/RuleBuilder.test.tsx`

**Approach:**
- **Navigation:** Add collapsible "AI Routing" group in sidebar. Extend NAV_ITEMS array with nested structure. Review Queue as separate top-level item with SWR-polled badge count
- **AI Destinations page:** Table of destinations with name, protocol, endpoint, status. Create/edit modal with auth type switching (API Key → single masked input, OAuth2 → client_id + client_secret + token_url, mTLS → cert/key file upload). "Test Connection" button with inline result display. Credentials shown as masked placeholders; "Replace" to update
- **Routing Rules page:** Ordered list with up/down arrow reorder buttons. Each rule shows: priority, name, conditions summary, destination, profile, enabled toggle. Create/edit form: tag dropdown (5 options), value input with autocomplete for Modality, destination picker, profile picker
- **Anonymization Profiles page:** List of profiles (presets marked). Clone button on presets. Profile editor: select base profile, override individual tag actions. Preview table showing tag name → action (grouped by Keep/Remove/Replace/Offset)
- **Readonly users:** Forms are view-only (disabled inputs), no create/edit/delete buttons

**Patterns to follow:**
- Existing page structure in `src/app/(protected)/studies/page.tsx`
- SWR data fetching with `fetcher<T>()` from `src/lib/api-client.ts`
- Dark theme styling from existing components
- `apiFetch()` for mutations (POST/PUT/DELETE)

**Test scenarios:**
- Happy path: AI Routing group appears in sidebar with 3 sub-items
- Happy path: Destination form switches auth fields based on selected auth type
- Happy path: Rule builder allows adding multiple tag conditions (AND)
- Happy path: Profile editor shows tag → action preview table
- Edge case: Empty states ("No destinations configured", "No routing rules")
- Error path: Connection test failure shows meaningful error message inline

**Verification:**
- `cd services/dashboard && npm test` passes
- Visual inspection: all 3 pages render with correct navigation, forms work, CRUD operations succeed against running backend

---

- [ ] **Unit 9: Dashboard - Operational UI**

**Goal:** Add the Review Queue page, enhance Study Detail with forwarding status, and add audit filtering view.

**Requirements:** R25-R26 (review queue UI), R35-R36 (review queue, study detail enhancement), R31 (audit filtering)

**Dependencies:** Unit 6 (review endpoints), Unit 5 (result lifecycle), Unit 7 (audit filtering endpoint)

**Files:**
- Create: `services/dashboard/src/app/(protected)/review/page.tsx`
- Modify: `services/dashboard/src/app/(protected)/studies/[aliasId]/page.tsx` (forwarding status)
- Modify: `services/dashboard/src/app/(protected)/audit/page.tsx` (incident filtering)
- Modify: `services/dashboard/src/components/StatusBadge.tsx` (new status values)
- Modify: `services/dashboard/src/components/PipelineProgress.tsx` (AI routing branch)
- Create: `services/dashboard/src/components/ReviewCard.tsx`
- Create: `services/dashboard/src/components/ForwardingStatus.tsx`
- Test: `services/dashboard/src/__tests__/ReviewQueue.test.tsx`
- Test: `services/dashboard/src/__tests__/ForwardingStatus.test.tsx`

**Approach:**
- **Review Queue:** List of pending_review studies. Each card shows: modality, study description, matched rule, destination, timestamp. Approve/reject buttons with confirmation toast. Empty state: "No studies pending review". Badge count in sidebar from SWR polling
- **Study Detail enhancement:** New "AI Routing" section below existing pipeline progress. Shows: matched rule name, destination name, forwarding status, AI result received (yes/no + timestamp), re-identification status, PACS delivery status. Uses the extended study statuses to drive the display
- **StatusBadge:** Add colors for new statuses: pending_review (amber), blocked (red), forwarding (blue), forwarded (blue), results_received (purple), reidentifying (purple), ai_completed (green), forwarding_failed (red)
- **PipelineProgress:** Add an alternate branch visualization for AI-routed studies. If study has `matched_destination_id`, show the AI routing path instead of the existing deliver/restore path
- **Audit filtering:** Add filter chips to audit page for event type (auth_failed, forwarding_failed, validation_failed) and time range picker

**Patterns to follow:**
- Existing `StatusBadge` component color mapping
- Existing `PipelineProgress` step rendering
- SWR polling pattern from studies list page (5s interval)
- Toast notifications pattern (if existing, or use simple inline status)

**Test scenarios:**
- Happy path: Review Queue shows pending_review studies with correct metadata
- Happy path: Approve button calls POST /review/{id}/approve and removes card from list
- Happy path: Study detail shows "Forwarded to [destination]" with timestamp
- Happy path: StatusBadge renders correct color for each new status
- Happy path: Audit page filters to show only forwarding_failed events
- Edge case: Review Queue empty state renders correctly
- Edge case: Study with no routing match shows standard pipeline (no AI routing section)
- Edge case: Study in forwarding_failed shows error details from audit log

**Verification:**
- `cd services/dashboard && npm test` passes
- Visual inspection: Review Queue shows/hides correctly, Study Detail shows AI routing section for routed studies, audit filtering works

## System-Wide Impact

- **Interaction graph:** The anon engine now queries `routing_rules` and `anon_profiles` tables (new DB reads). The gateway gains 5 new routers (destinations, rules, profiles, review, results). Two new services (forward_engine, result_engine) are added to Docker Compose. The C-STORE handler gains tag extraction. The Secure Ledger stores additional PHI fields (AccessionNumber). The dashboard gains 5 new pages and updated components
- **Error propagation:** Forward engine failures propagate as `forwarding_failed` status visible in dashboard. Result engine failures propagate similarly. Webhook auth failures are 401 responses logged in audit. All failures are idempotent (can be retried manually or via re-enqueue)
- **State lifecycle risks:** The branching state machine creates the risk of studies getting stuck in intermediate states (`forwarding`, `reidentifying`). Mitigated by periodic stale scans in forward_engine and result_engine (same pattern as existing anon engine 300s stale scan)
- **API surface parity:** All new gateway endpoints follow existing patterns (JWT auth, error response convention, org_id scoping). The webhook endpoint is the only endpoint with non-JWT auth (HMAC/bearer per destination)
- **Unchanged invariants:** The existing study pipeline (receiving → received → anonymising → anonymised → delivered → restoring → restored) is unchanged. Auto-send behavior is preserved for non-routed studies. The PACS Simulator continues to work as-is. Existing API endpoints are not modified

## Risks & Dependencies

| Risk | Mitigation |
|------|------------|
| Anonymization engine rewrite introduces PHI leak | Comprehensive test coverage comparing Strict profile output to current behavior. Regression tests verifying all 36 existing PHI tags are still removed |
| Database migration fails on existing volumes | Migration script is idempotent (IF NOT EXISTS). Tested against fresh AND existing volumes before release |
| DICOMweb STOW-RS implementation has vendor-specific quirks | Start with one target vendor's endpoint for testing. Use standard multipart/related format per DICOMweb spec |
| Webhook HMAC implementation has timing attack vulnerability | Use `hmac.compare_digest()` for constant-time comparison |
| Forward engine outbound HTTPS blocked by hospital firewall | Document prerequisite: hospital must allow outbound HTTPS from platform host. Consider HTTP_PROXY support |
| Re-identification of DICOM-SR is different from raw DICOM | P0 scope limited to raw DICOM pass-through. DICOM-SR handling deferred to later phases |
| Studies stuck in intermediate states after service restart | Orphan recovery + periodic stale scan (established pattern). Both new workers implement this |

## Documentation / Operational Notes

- `CLAUDE.md` must be updated: add forward_engine and result_engine to the service map, update the study status state machine diagram, add new queue names, document new API endpoints
- Docker Compose changes: 2 new services, forward_engine needs `frontend` + `backend` + `storage` networks, result_engine needs `backend` + `storage` networks
- Migration guide for existing deployments: `psql -f infra/postgres/ledger/migrations/004_ai_routing_tables.sql`
- The `make test` target should include the two new services: `uv run pytest services/forward_engine -v` and `uv run pytest services/result_engine -v`

## Phased Delivery

### Phase 1 (MVP — Units 1-9)
Everything above. Delivers the core value proposition: configure routing rules → anonymize with profiles → forward to AI vendors → receive results via webhook → re-identify → push to PACS.

### Phase 2 (Follow-up)
- DICOM C-STORE return channel (R17 P1): Dedicated AE Title in DICOM SCP for AI result ingest
- PDF → DICOM Encapsulated PDF normalizer (R19 P1): pydicom-based PDF wrapping
- Data retention auto-delete engine (R29): Background scheduler that purges expired studies/mappings
- Overdue study alerting (R22b): Periodic scan for forwarded studies past timeout

### Phase 3 (Future)
- Polling return channel (R17 P2): New poll worker service
- Image → Secondary Capture normalizer (R19 P2)
- JSON → DICOM Structured Report normalizer (R19 P2)
- Connection testing for C-STORE destinations (C-ECHO)

## Sources & References

- **Origin document:** [docs/brainstorms/2026-04-11-001-enterprise-ai-routing-platform-requirements.md](docs/brainstorms/2026-04-11-001-enterprise-ai-routing-platform-requirements.md)
- Anonymise function: `services/anon_engine/anon_engine/anonymise.py`
- Worker pattern: `services/restore_engine/restore_engine/main.py`
- C-STORE handler: `services/dicom_scp/dicom_scp/handler.py`
- Deliver worker: `services/dicom_scp/dicom_scp/deliver.py`
- Restore/re-identification: `services/restore_engine/restore_engine/restore.py`
- Secure Ledger: `services/secure_ledger/app/routers/internal.py`
- Dashboard layout: `services/dashboard/src/app/(protected)/layout.tsx`
- Study status: `packages/shared/shared/study_status.py`
- Queue names: `packages/shared/shared/queue_names.py`
- DB schema: `infra/postgres/ledger/init/01_schema.sql`
- Institutional learnings: `docs/solutions/test-failures/`, `docs/solutions/integration-issues/`, `docs/solutions/build-errors/`
