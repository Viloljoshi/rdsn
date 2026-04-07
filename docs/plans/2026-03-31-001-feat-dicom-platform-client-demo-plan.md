---
title: "feat: Build Client Demo — End-to-End DICOM Anonymisation Pipeline (Phases 2–9)"
type: feat
status: completed
date: 2026-03-31
origin: docs/brainstorms/2026-03-31-client-demo-requirements.md
deepened: 2026-03-31
---

# feat: Build Client Demo — End-to-End DICOM Anonymisation Pipeline

## Overview

Phase 1 infrastructure is complete and running. This plan builds Phases 2–9 in demo scope: Auth, DICOM SCP ingest, Anonymisation Engine, Secure Ledger, REST API, Restore Engine, Audit Log, and Admin Dashboard. The result is a live end-to-end demo where a PACS simulator sends a real DICOM file via C-STORE, the platform anonymises it, and an executive can watch the study pipeline transition in the Admin Dashboard in real time.

## Problem Frame

A dual audience needs to be impressed in the same demo session: (1) a hospital/PACS technical team who needs to see the DICOM protocol in use, and (2) a non-technical executive who needs to see a polished dashboard with compliance badges, pipeline status, and audit trail. Phase 1 has the infrastructure; it has no working pipeline. This plan delivers the minimum real pipeline needed for a convincing demo — production hardening (pixel PHI, LDAP/SSO, Kubernetes, audit hash chaining) is explicitly out of scope.

## Requirements Trace

From `docs/brainstorms/2026-03-31-client-demo-requirements.md`:

- R1–R3: JWT Auth — two demo users, gateway enforcement
- R4–R7: DICOM SCP — C-STORE ingest → MinIO + Valkey queue + PostgreSQL row
- R8–R14: Anonymisation Engine — 35 PHI tags stripped, alias_id, Secure Ledger call, status update
- R15–R17: Secure Ledger — AES-256-GCM per-org encryption, REST internal API
- R18–R21: REST API — studies list, study detail, download anonymised, restore upload
- R22–R27: Restore Engine — PHI re-injection, SHA-256 logging, status to "restored"
- R28–R30: Audit Log — append-only, REST queryable, visible in dashboard
- R31–R37: Admin Dashboard — Next.js 15, study pipeline, audit viewer, compliance badges, SWR polling
- R38–R39: Demo Runbook + public DICOM sample set

## Scope Boundaries

- No pixel PHI OCR masking (R23 in main requirements)
- No LDAP/SSO — two hardcoded demo users only
- No audit hash chaining (append-only log, no tamper evidence)
- No Kubernetes / Helm
- No per-org key rotation — one AES-256-GCM key per org acceptable
- No DICOM SCU outbound push — restore is served via REST download only
- No webhook delivery
- No Grafana custom dashboards beyond what is already provisioned

## Context & Research

### Relevant Code and Patterns

- `services/gateway/app/main.py` — app factory pattern: `create_app()` + `app = create_app()` entry point. All new services follow this shape.
- `services/gateway/app/config.py` — `GatewaySettings(BaseAppSettings)` — new services subclass `BaseAppSettings` with service-specific fields.
- `packages/shared/shared/settings.py` — `BaseAppSettings` with `log_level` and `service_name`. New services extend, do not duplicate.
- `packages/shared/shared/metrics.py` — `make_instrumentator()` factory; call `.instrument(app)` and `.expose(app)` in `create_app()`, NOT in lifespan, so `ASGITransport` test transport works.
- `packages/shared/shared/health.py` — `make_health_router()` factory; every FastAPI service includes this.
- `packages/shared/shared/logging.py` — `configure_logging()` called at module level before `create_app()`.
- `services/gateway/conftest.py` — `sys.path.insert(0, str(Path(__file__).parent))` — every new service needs this.
- `infra/postgres/ledger/init/01_schema.sql` — currently only `CREATE EXTENSION IF NOT EXISTS pgcrypto;`. The full DDL lives here and is auto-run by the Postgres entrypoint on first start.
- `infra/postgres/audit/init/01_schema.sql` — same: pgcrypto only, DDL stub awaiting Phase 8.
- `docker-compose.yml` — network topology: `frontend` (gateway↔host), `backend` (internal:true), `storage` (minio), `monitoring` (prometheus+grafana). All new services join `backend` + `monitoring`. The DICOM SCP also joins `storage`. The dashboard joins `frontend`.
- `infra/prometheus/prometheus.yml` — service port stubs already present: auth:8001, anon-engine:8002, restore-engine:8003, secure-ledger:8004, audit-log:8005, dicom-adapter:8006.

### Institutional Learnings

- **PostgreSQL healthchecks** (`docs/solutions/build-errors/docker-compose-healthcheck-postgres-minio-2026-03-31.md`): Use `$$POSTGRES_USER` (set by the postgres image) in `pg_isready`, NOT `$$LEDGER_DB_USER` or `$$AUDIT_DB_USER` (host env vars not present in container). Both databases are already using the correct pattern in the current `docker-compose.yml`.
- **MinIO healthcheck**: Use `curl -f http://localhost:9000/minio/health/live`. `wget` is absent from the MinIO image. Already correctly set.
- **uv workspace pytest namespace collision** (`docs/solutions/test-failures/uv-workspace-pytest-fastapi-asgi-lifespan-2026-03-31.md`): Every new service directory must have a `services/<name>/conftest.py` with `sys.path.insert`. Root `pyproject.toml` already has `addopts = "--import-mode=importlib"` and `asyncio_mode = "auto"`. Do not add `__init__.py` to test directories.
- **ASGI lifespan and `ASGITransport`**: `httpx.ASGITransport` does not fire ASGI lifespan startup. Register all routes (including `instrumentator.expose()`) in `create_app()`, not in lifespan. Reserve lifespan for connection pool init/teardown only.
- **Valkey password constraint**: Alphanumeric only — no `/+=$@!`. Already documented in docker-compose comments. Redis URL format: `redis://:${VALKEY_PASSWORD}@valkey:6379/0` (empty username, colon before password).

### External References

- **pynetdicom 3.0.4**: Use `block=True` standalone container (not embedded in FastAPI). Use `event.encoded_dataset()` for raw bytes storage (no decode overhead, valid Part 10 file). `AllStoragePresentationContexts` + `ALL_TRANSFER_SYNTAXES` for demo-scope acceptance of any DICOM file.
- **pydicom 3.0.2**: Read from `BytesIO(raw_bytes)` → `dcmread()`. Anonymise with `ds.walk(callback)` for recursive PHI tag removal. Always call `ds.remove_private_tags()`. Write back via `save_as(buf, enforce_file_format=True)`. UIDs must be *replaced* (not deleted) — Safe Harbor requires replacement to preserve study correlation.
- **PyJWT** (not python-jose — python-jose is abandoned, has unpatched CVEs, and the official FastAPI docs migrated to PyJWT in mid-2024 PR #11589). HS256 with a 32-byte random secret is correct for a demo with a shared secret.
- **FastAPI JWT pattern**: `OAuth2PasswordBearer` + `Depends(get_current_user)` — idiomatic, OpenAPI-integrated. Pass `dependencies=[Depends(get_current_user)]` to the `FastAPI()` constructor to protect all routes globally.
- **CORS**: `allow_credentials=True` forbids wildcard origins/methods/headers by CORS spec — must be explicit lists. Add `CORSMiddleware` before other middleware and before routing.
- **Next.js 15** (App Router — Pages Router is maintenance mode). `'use client'` components for all dashboard views (no SSR needed). SWR with `refreshInterval: 5000` for live status polling.
- **Token storage**: Module-level in-memory variable (`let _token: string | null = null`) — XSS-safe, survives SPA navigation. For demo, re-login on page refresh is acceptable. `sessionStorage` is a pragmatic upgrade if needed.
- **shadcn/ui + Tailwind CSS**: Current community consensus for fast internal dashboards in Next.js 15. Copy-paste components (not an installed library). Use: `Table`, `Badge`, `Card`, `Sheet`/`Dialog`.
- **MinIO Python SDK**: `minio.put_object()` requires explicit `length` parameter for non-chunked uploads. Stream via `io.BytesIO(raw_bytes)`.

## Key Technical Decisions

- **DICOM SCP as standalone service (`block=True`)**: pynetdicom's blocking server is designed to own the main thread. Embedding it in FastAPI/uvicorn would fight two event loops. Separate container enables independent scaling, separate network exposure (port 11112 ≠ port 8000), and clean SIGTERM handling.
- **`event.encoded_dataset()` for MinIO storage**: Zero-cost raw bytes path — no decode/re-encode risk, valid DICOM Part 10 file, ready for `dcmread()` downstream. Only use `event.dataset` if tag values are needed at receive time.
- **`study_id = StudyInstanceUID`**: DICOM standard identifier, present in every file, stable across series/instances within a study. Enables natural idempotency — upsert on `studies` table using `study_instance_uid` as the unique key. A random UUID would make deduplication impossible and would cause visible bugs (two dashboard rows for one study) during demo.
- **`org_id` hardcoded in SCP env config as `"demo-org"`**: The SCP receives no JWT. AE Title mapping adds complexity with no demo value. One demo org is sufficient; the JWT claims for demo users must embed the same value.
- **Status enum canonical definition in `packages/shared`**: `StudyStatus(str, Enum)` with values `received`, `anonymising`, `anonymised`, `delivered`, `restoring`, `restored`. All services import from `shared.study_status` — no bare strings that can drift across services.
- **`BLMOVE` for atomic at-least-once job delivery**: `BLMOVE("anon_jobs", "anon_jobs_processing", timeout=0, src="LEFT", dest="RIGHT")` is the single atomic blocking command (Valkey 8 / Redis 6.2+, redis-py 7.4.0). The two-command `BRPOP` + `LPUSH` alternative is NOT atomic — a crash between the two commands loses the job permanently. `BLMOVE` eliminates this window. Same pattern for `restore_jobs` / `restore_jobs_processing`.
- **`delivered` set by `GET /studies/{alias_id}/anonymised`**: The only delivery mechanism in demo scope is REST download. Gateway handler writes `status = "delivered"` after successful MinIO stream. This makes the pipeline transition visible in the dashboard when the presenter clicks "Download".
- **`restoring` set by `POST /studies/{alias_id}/restore`**: Gateway handler updates status synchronously before returning 202. Restore Engine updates to `restored` on completion. Presenter sees the state change immediately after upload.
- **PyJWT over python-jose**: python-jose is abandoned (last release 2021, unpatched CVEs). FastAPI official docs migrated to PyJWT in 2024. HS256 with a 32-byte random secret is sufficient for demo scope.
- **Auth service on `backend` network only — gateway proxies `/auth/token`**: The auth service has no published port and is NOT on the `frontend` network. Placing it on `frontend` would create a second external ingress that bypasses CORS middleware, JWT enforcement, and audit logging — a visible architecture violation to the technical buyer. Instead, Unit 4 adds a `POST /auth/token` reverse-proxy route on the gateway that forwards to `http://auth:8001/auth/token`. The dashboard calls `NEXT_PUBLIC_API_URL/auth/token` (the gateway), not auth directly. This preserves the single-external-ingress invariant.
- **`JWT_SECRET` shared by exactly two services — Auth (signs) and Gateway (verifies)**: No other service receives this env var. Any other service that could verify tokens could also forge them (HS256 signing key = verification key). If the plan drifts to passing `JWT_SECRET` to additional services, it must switch to RS256 (asymmetric signing).
- **`study_id` (StudyInstanceUID) is never returned in API responses**: StudyInstanceUID is a PHI-correlatable identifier — institutional OIDs are frequently embedded in its prefix, and it enables re-identification across studies. `alias_id` is the only externally visible study identifier. Internal DB joins use `study_id`; all REST API response schemas project `alias_id` only. This constraint propagates to Units 5, 8, and the Secure Ledger schema.
- **`BLMOVE` for atomic job queue pickup (not BRPOP + LPUSH)**: The two-command `BRPOP` → `LPUSH` sequence has a crash window between commands where the job exists in neither list. `BLMOVE("anon_jobs", "anon_jobs_processing", timeout=0, src="LEFT", dest="RIGHT")` is a single atomic command (Valkey 8 / Redis 6.2+, supported by redis-py 7.4.0). The return value of `BLMOVE` is stored as-is and used verbatim for `LREM` on success — any JSON re-serialisation would change byte ordering and cause `LREM` to find 0 matches.
- **Conditional status updates — `UPDATE WHERE status IN (...)`**: Status transitions must be forward-only. Each `UPDATE` specifies the valid predecessor state(s): `anonymising` only from `received`; `anonymised` only from `anonymising`; `delivered` only from `anonymised` (idempotent on re-download); `restoring` only from `anonymised` or `delivered`; `restored` only from `restoring`. This prevents status regression on duplicate jobs or concurrent requests.
- **`GET /studies/{alias_id}/anonymised` delivers, then marks — not marks then delivers**: The status `delivered` update fires after the stream completes successfully, not before. A partial download should not advance the status. Use a streaming completion callback or a background task that fires on stream close. The endpoint remains fully functional (serves the file) regardless of current status — re-downloads after `delivered` are allowed.
- **Next.js served as its own container on port 3001**: Matches the brainstorm decision and the full Phase 9 architecture. No nginx reverse proxy needed for demo.
- **`pwdlib[argon2]` for demo password hashing**: Replaces the deprecated `passlib`. Official current recommendation alongside PyJWT in FastAPI docs. For demo, the hashed passwords for admin/readonly are generated once and stored as env vars.

## Open Questions

### Demo Scope Boundary — Accepted Security Trade-offs

The following limitations are intentional for demo scope. They must be disclosed before showing the demo as evidence of production-ready HIPAA compliance. Each item names the production path required before the gap is closed.

| Risk accepted for demo | Production path |
|---|---|
| No AE Title allowlist on DICOM SCP — any source can C-STORE | Per-org AE Title allowlist table, enforced at SCP handler before MinIO write |
| No auth on Secure Ledger internal endpoints — backend network isolation only | Mutual TLS or service-to-service Bearer tokens between internal services |
| No auth on Audit Log write endpoint — any internal service can fabricate entries | Same as above; without this, the Audit Log is not a reliable compliance artifact |
| No rate limiting on `POST /auth/token` | Redis-backed rate limiter on the gateway per-IP |
| No JWT token revocation | Short-lived tokens (15 min) + refresh token flow backed by a revocation list |
| AES-256-GCM nonces are 96-bit random (collision risk at ~2^32 encryptions per key) | Counter-based nonces or per-record HKDF key derivation for production volumes |
| `JWT_SECRET` is HS256 shared between Auth and Gateway — compromise of either service exposes both | RS256 asymmetric signing in production; Auth holds private key, Gateway holds public key only |

### Resolved During Planning

- **What is `org_id` for C-STORE ingest?** Hardcode `"demo-org"` in DICOM SCP env config. JWT demo users embed `org_id = "demo-org"`. All MinIO paths, Valkey job payloads, and Ledger lookups use this value. *(see origin: docs/brainstorms/2026-03-31-client-demo-requirements.md)*
- **Is `study_id` the StudyInstanceUID or a platform UUID?** `StudyInstanceUID` — natural deduplication, DICOM standard, present in every file. *(see flow analysis Gap C3)*
- **What is the complete status enum?** `received → anonymising → anonymised → delivered → restoring → restored`. Defined in `packages/shared/shared/study_status.py`. *(see flow analysis Gap I5 / C6 / C7)*
- **Who owns the `studies` table row?** SCP creates the row at `received` status on first C-STORE receive. All downstream services update it. Uses upsert on `study_instance_uid` for idempotency. *(see flow analysis Gap C1 / C4)*
- **Who sets `delivered`?** `GET /studies/{alias_id}/anonymised` gateway handler. *(see flow analysis Gap C8)*
- **How does the dashboard detect status changes?** SWR `refreshInterval: 5000`. Stop polling when all visible studies are in terminal state (`restored`). `anonymised` and `delivered` are intermediate states — polling must continue through them so the restore flow is visible in real time. *(see flow analysis Gap I1)*
- **What JWT library?** PyJWT — python-jose is abandoned. *(see external research)*
- **SHA-256 integrity check semantics (R27)?** On restore, compute SHA-256 of the restored file and store it alongside `sha256_original` in the studies table. Do not compare them directly (restored file has different binary content due to re-injected PHI tags). Log both checksums for auditability.
- **`Content-Disposition` on DICOM download**: Gateway sets `Content-Disposition: attachment; filename="{alias_id}.dcm"` so the browser prompts a save dialog with a recognizable filename. *(see flow analysis Gap I2)*

### Deferred to Implementation

- **Exact DICOM PS3.15 tag list**: The 35+ tags to strip are defined in code. The `_remove_phi_callback` pattern is established; the exact tag list may need review by a clinical informatics specialist for production use.
- **MinIO multipart vs single-part upload threshold**: For large DICOM files (CT series can exceed 500MB), the MinIO SDK's `put_object` with explicit length may require chunking. Evaluate during Anon Engine implementation.
- ~~**LMOVE vs BRPOPLPUSH compatibility**: Verify that the `redis-py` 7.4.0 client (already in lock file) exposes `lmove()`. If not, fall back to the two-command `RPOPLPUSH` / `BRPOP` equivalent.~~ **Resolved**: `redis-py` 7.4.0 exposes `blmove()` (blocking variant of `lmove()`). This is the correct method — `BLMOVE` is the atomic blocking move supported by Valkey 8 (Redis 6.2+). No fallback needed.
- **AES-256-GCM key format**: The per-org key is a base64-encoded 32-byte random value stored as env var `LEDGER_ORG_KEY_<ORG_ID>`. Key derivation and storage format to be confirmed during Secure Ledger implementation.
- **Next.js `NEXT_PUBLIC_API_URL` for Docker networking**: In-browser requests use `http://localhost:8000`. If the Next.js container makes server-side requests (not needed for demo scope), it would use `http://gateway:8000`. Confirm no Server Components fetch data directly.

## High-Level Technical Design

> *This illustrates the intended approach and is directional guidance for review, not implementation specification. The implementing agent should treat it as context, not code to reproduce.*

### End-to-End Data Flow (Demo Scope)

```mermaid
sequenceDiagram
    participant PACS as PACS Simulator<br/>(Orthanc/storescu)
    participant SCP as dicom-scp<br/>:11112
    participant MinIO as MinIO
    participant Valkey as Valkey<br/>(queue)
    participant Anon as anon-engine
    participant Ledger as secure-ledger<br/>:8004
    participant DB as db-ledger<br/>(PostgreSQL)
    participant GW as gateway<br/>:8000
    participant User as Demo User<br/>(Dashboard)

    PACS->>SCP: C-STORE (DICOM file)
    SCP->>MinIO: PUT originals/{org_id}/{study_uid}.dcm
    SCP->>DB: INSERT studies (study_uid, status=received)
    SCP->>Valkey: RPUSH anon_jobs {org_id, study_uid, s3_key}
    SCP-->>PACS: C-STORE success (0x0000)

    Valkey->>Anon: BLMOVE anon_jobs → anon_jobs_processing
    Anon->>MinIO: GET originals/...
    Note over Anon: Strip 35 PHI tags<br/>Generate alias_id (UUID4)<br/>Replace UIDs with aliases
    Anon->>MinIO: PUT anonymised/{org_id}/{alias_id}.dcm
    Anon->>Ledger: POST /internal/ledger/store (PHI + alias_id, AES-256-GCM)
    Ledger->>DB: INSERT alias_mappings (alias_id, encrypted_phi)
    Anon->>DB: UPDATE studies SET status=anonymised, alias_id=...
    Anon->>Valkey: LREM anon_jobs_processing

    User->>GW: GET /studies (JWT Bearer)
    GW-->>User: [{study_uid, alias_id, status: "anonymised", ...}]

    User->>GW: GET /studies/{alias_id}/anonymised (JWT)
    GW->>MinIO: GET anonymised/...
    GW->>DB: UPDATE studies SET status=delivered
    GW-->>User: DICOM file stream (Content-Disposition: attachment)

    User->>GW: POST /studies/{alias_id}/restore (multipart, JWT)
    GW->>MinIO: PUT processed/{org_id}/{alias_id}/{filename}
    GW->>DB: UPDATE studies SET status=restoring
    GW->>Valkey: LMOVE restore_jobs ← {org_id, alias_id, s3_key, actor}
    GW-->>User: 202 Accepted

    Valkey->>Anon: BRPOP restore_jobs (Restore Engine)
    Note over Anon: Re-inject PHI tags from Ledger<br/>Write restored file<br/>Log SHA-256 checksums
    Anon->>Ledger: GET /internal/ledger/{org_id}/{alias_id}
    Ledger-->>Anon: Decrypted PHI tags
    Anon->>MinIO: PUT processed/{org_id}/{alias_id}/restored_{filename}
    Anon->>DB: UPDATE studies SET status=restored
    Anon->>Valkey: LREM restore_jobs_processing

    User->>GW: GET /studies (polling, every 5s)
    GW-->>User: [{..., status: "restored"}]
```

### Service Architecture (Docker Compose Networks)

```
                    ┌─────────────────────────────────────────┐
Host / Browser      │  frontend network (bridge)              │
port 8000 ──────────┤  gateway:8000                           │
port 3001 ──────────┤  dashboard:3001                         │
port 11112 ─────────┤  dicom-scp:11112 ───────────────────────┤─────────────┐
                    └─────────────────────────────────────────┘             │
                              │                                              │
                    ┌─────────▼────────────────────────────────┐            │
                    │  backend network (internal: true)        │            │
                    │  gateway ── auth:8001 ── secure-ledger:8004           │
                    │  anon-engine ── restore-engine           │            │
                    │  audit-log:8005                          │            │
                    │  db-ledger (Postgres) ── db-audit        │            │
                    │  valkey                                  │            │
                    └──────────────────────────────────────────┘            │
                              │                                              │
                    ┌─────────▼────────────────────────────────┐            │
                    │  storage network (bridge)                │            │
                    │  minio:9000                              │            │
                    │  gateway ── dicom-scp ── anon-engine ────┤────────────┘
                    │  restore-engine                          │
                    └──────────────────────────────────────────┘
```

## Implementation Units

### Phase A: Shared Foundation

- [ ] **Unit 1: Database Schemas — `studies`, `alias_mappings`, `audit_events` tables**

**Goal:** Define the PostgreSQL DDL for both databases so all downstream services have a stable schema to write against. This unblocks every other unit.

**Requirements:** R4 (study row on ingest), R14 (status update), R24 (ledger store), R26 (restore status), R28–R29 (audit records), R33 (dashboard reads from studies)

**Dependencies:** None — schema files exist as stubs

**Files:**
- Modify: `infra/postgres/ledger/init/01_schema.sql`
- Modify: `infra/postgres/audit/init/01_schema.sql`

**Approach:**
- `alias_ledger` database (db-ledger):
  - `studies` table: `id BIGSERIAL PK`, `org_id TEXT NOT NULL`, `study_instance_uid TEXT NOT NULL`, `alias_id UUID`, `status TEXT NOT NULL` (check constraint on canonical enum values), `sha256_original TEXT`, `sha256_anonymised TEXT`, `sha256_restored TEXT`, `created_at TIMESTAMPTZ DEFAULT now()`, `updated_at TIMESTAMPTZ DEFAULT now()`, `UNIQUE(org_id, study_instance_uid)` for upsert idempotency.
  - `alias_mappings` table: `alias_id UUID PK`, `org_id TEXT NOT NULL`, `encrypted_phi BYTEA NOT NULL` (AES-256-GCM ciphertext), `nonce BYTEA NOT NULL`, `created_at TIMESTAMPTZ DEFAULT now()`.
  - `updated_at` trigger: standard `SET updated_at = now()` trigger function on `studies`.
- `audit_log` database (db-audit):
  - `audit_events` table: `id BIGSERIAL PK`, `event_type TEXT NOT NULL`, `org_id TEXT NOT NULL`, `study_instance_uid TEXT`, `alias_id UUID`, `actor TEXT`, `outcome TEXT NOT NULL`, `created_at TIMESTAMPTZ DEFAULT now()`, `metadata JSONB` (for additional context per event type).
  - Index: `(org_id, created_at DESC)` for dashboard audit viewer queries.
- `pgcrypto` extension already enabled — no change needed.
- After writing, tear down and restart the stack (`make destroy FORCE=1 && make up`) to verify schemas are created cleanly on fresh volume init.

**Test scenarios:**
- Happy path: `make destroy FORCE=1 && make up` — both databases start healthy, `psql` into each container confirms tables exist with correct columns and constraints.
- Edge case: schema file has a syntax error — container starts but schema fails silently. Verify by running `\d studies` inside the container.

**Verification:** `docker exec dicom-platform-db-ledger-1 psql -U postgres alias_ledger -c "\d studies"` returns the expected column list. Same for `audit_events` in db-audit.

---

- [ ] **Unit 2: Shared Package — `StudyStatus` enum, AES-256-GCM utilities**

**Goal:** Add the canonical status enum and cryptography helpers to `packages/shared` so all services import from a single source of truth.

**Requirements:** R14, R26 (status transitions), R15 (AES-256-GCM), R10 (alias_id generation)

**Dependencies:** Unit 1 (schema defines the check constraint values; they must match the enum)

**Files:**
- Create: `packages/shared/shared/study_status.py`
- Create: `packages/shared/shared/crypto.py`
- Modify: `packages/shared/shared/__init__.py` (re-export if needed)
- Modify: `packages/shared/pyproject.toml` (add `cryptography` dependency)
- Test: `packages/shared/tests/test_study_status.py`
- Test: `packages/shared/tests/test_crypto.py`

**Approach:**
- `StudyStatus(str, Enum)`: values `received`, `anonymising`, `anonymised`, `delivered`, `restoring`, `restored`. Inherits from `str` so values serialize cleanly to JSON and PostgreSQL TEXT without `.value` calls.
- `crypto.py`: `encrypt_phi(plaintext: bytes, key: bytes) -> tuple[bytes, bytes]` (returns ciphertext, nonce); `decrypt_phi(ciphertext: bytes, nonce: bytes, key: bytes) -> bytes`. Uses `cryptography.hazmat.primitives.ciphers.aead.AESGCM`. Key is a 32-byte value decoded from base64 env var.
- No external AES library beyond the `cryptography` package (already standard, well-maintained, no CVEs in this use case).

**Patterns to follow:**
- `packages/shared/shared/metrics.py` — simple factory functions, no classes when not needed.

**Test scenarios:**
- Happy path: `StudyStatus.received` serializes to `"received"` in JSON.
- Happy path: `encrypt_phi` + `decrypt_phi` round-trip returns original plaintext.
- Edge case: `decrypt_phi` with wrong key raises `InvalidTag` exception (do not return garbage data).
- Edge case: `decrypt_phi` with tampered ciphertext raises `InvalidTag`.

**Verification:** `uv run pytest packages/shared/ -v` passes all existing tests plus new ones.

---

### Phase B: Auth Service

- [ ] **Unit 3: Auth Service — `POST /auth/token`, JWT issuance**

**Goal:** Standalone FastAPI service on port 8001 that issues HS256 JWTs for two hardcoded demo users (`admin`, `readonly`).

**Requirements:** R1–R3 (JWT auth, two demo users, gateway enforcement precondition)

**Dependencies:** Unit 2 (shared package patterns)

**Files:**
- Create: `services/auth/pyproject.toml` (depends on `shared`, `PyJWT[crypto]`, `pwdlib[argon2]`, `uvicorn`)
- Create: `services/auth/Dockerfile` (follows gateway multi-stage pattern)
- Create: `services/auth/app/__init__.py`
- Create: `services/auth/app/main.py` (create_app factory)
- Create: `services/auth/app/config.py` (AuthSettings: jwt_secret, demo user password hashes, token_expire_minutes)
- Create: `services/auth/app/routers/__init__.py`
- Create: `services/auth/app/routers/auth.py` (POST /auth/token)
- Create: `services/auth/conftest.py` (sys.path.insert)
- Test: `services/auth/tests/__init__.py`
- Test: `services/auth/tests/test_auth.py`
- Modify: `docker-compose.yml` (add auth service, port 8001, backend + monitoring networks)
- Modify: `.env.example` (JWT_SECRET, AUTH_ADMIN_PASSWORD_HASH, AUTH_READONLY_PASSWORD_HASH)

**Approach:**
- `POST /auth/token` accepts `application/x-www-form-urlencoded` with `username` + `password` (standard `OAuth2PasswordRequestForm`).
- Two demo user records are in-memory dicts derived from `AuthSettings` env vars — no database. `admin` user: `org_id = "demo-org"`, `role = "admin"`. `readonly` user: same `org_id`, `role = "readonly"`.
- JWT payload: `{"sub": username, "org_id": "demo-org", "role": "admin|readonly", "exp": ..., "iat": ...}`. HS256 signed with `JWT_SECRET`.
- Password hashes generated once with `pwdlib.PasswordHash.recommended()` and stored as env vars so the Dockerfile does not embed credentials.
- No token refresh endpoint for demo — re-login on expiry.
- `/health/live`, `/health/ready` from `make_health_router()`. `/metrics` from `make_instrumentator()`.

**Patterns to follow:**
- `services/gateway/app/main.py` — app factory, lifespan (empty for auth), instrumentator setup.
- `services/gateway/app/config.py` — settings subclass pattern.
- `services/gateway/app/routers/health.py` — router factory.

**Test scenarios:**
- Happy path: `POST /auth/token` with valid admin credentials returns `{"access_token": "...", "token_type": "bearer"}`.
- Happy path: JWT payload decoded from response contains correct `org_id`, `role`, `sub`, `exp` claims.
- Error path: wrong password returns 401 with `WWW-Authenticate: Bearer` header.
- Error path: unknown username returns 401.
- Edge case: missing `username` or `password` field returns 422 (FastAPI validation).
- Happy path: `GET /health/live` returns 200.

**Verification:** `uv run pytest services/auth/ -v` passes. Auth service starts in Docker Compose and `curl -X POST http://localhost:8001/auth/token -d "username=admin&password=<demo_password>"` returns a JWT.

---

- [ ] **Unit 4: Gateway — JWT middleware, CORS, studies router stub**

**Goal:** Add `Depends(get_current_user)` protection to all Gateway routes (except `/health/*` and `/metrics`), CORS for the Next.js dashboard, a `/auth/token` reverse-proxy route to the Auth service, and a placeholder for the studies router.

**Requirements:** R2–R3 (gateway JWT enforcement), R35 (structured JSON errors), CORS for R31 dashboard

**Dependencies:** Unit 3 (Auth service must exist to generate valid tokens for tests)

**Files:**
- Create: `services/gateway/app/dependencies.py` (get_current_user, require_admin, require_operator)
- Create: `services/gateway/app/routers/auth_proxy.py` (`POST /auth/token` reverse-proxy to auth service)
- Create: `services/gateway/app/routers/studies.py` (stub with R18–R21 signatures, 501 responses)
- Modify: `services/gateway/app/main.py` (add CORSMiddleware, add auth proxy router unprotected, add studies router protected)
- Modify: `services/gateway/app/config.py` (add jwt_secret, frontend_origin, auth_service_url fields)
- Modify: `services/gateway/pyproject.toml` (add PyJWT[crypto], httpx for proxy)
- Modify: `docker-compose.yml` (add JWT_SECRET, FRONTEND_ORIGIN, AUTH_SERVICE_URL=http://auth:8001 env vars to gateway)
- Test: `services/gateway/tests/test_auth_middleware.py`
- Test: `services/gateway/tests/test_auth_proxy.py`

**Approach:**
- `POST /auth/token` proxy route (on an unprotected router — no auth dependency): forward the raw form-encoded body to `http://auth:8001/auth/token` via httpx, return the auth service's response verbatim. This is the single external entry point for login — the auth service has no published host port and is not on the `frontend` network.
- `get_current_user` dependency: `OAuth2PasswordBearer(tokenUrl="/auth/token")` — relative URL so it works in OpenAPI UI via the gateway. Decode the Bearer token with `PyJWT.decode()` using `JWT_SECRET`. Extract `org_id`, `role`, `sub`. Raise 401 on `InvalidTokenError`.
- `require_admin(user = Depends(get_current_user))` — raises 403 if `role != "admin"`. `require_operator` allows `admin` or `operator`.
- Apply global auth protection: pass `dependencies=[Depends(get_current_user)]` to the protected router group only. Health, metrics, and auth proxy routes are on unprotected routers — do NOT apply the global dependency to the whole `FastAPI()` instance.
- `CORSMiddleware`: `allow_origins=[settings.frontend_origin]`, `allow_credentials=True`, explicit methods and headers. Add before other middleware.
- Studies router stub: return `501 Not Implemented` with JSON body for all routes — prevents 404s during incremental development.

**Patterns to follow:**
- `services/gateway/app/routers/health.py` — router separation pattern.
- `packages/shared/shared/middleware.py` — RequestContextMiddleware placement relative to CORS.

**Test scenarios:**
- Happy path: request with valid JWT passes through and reaches the handler.
- Error path: request without Authorization header returns 401.
- Error path: request with expired JWT returns 401.
- Error path: request with JWT signed with wrong secret returns 401.
- Happy path: `POST /auth/token` with valid credentials is proxied to the auth service and returns a JWT (integration — requires auth service running).
- Happy path: CORS preflight `OPTIONS` to `/studies` with `Origin: http://localhost:3001` returns 200 with correct CORS headers.
- Error path: CORS request from non-whitelisted origin does not return `Access-Control-Allow-Origin`.
- Integration: `GET /health/live` with no Authorization header returns 200 (health routes bypass auth).
- Integration: `POST /auth/token` route bypasses auth check (no 401 on unauthenticated request).

**Verification:** `uv run pytest services/gateway/ -v` passes all existing tests plus new auth tests. `curl -H "Authorization: Bearer <invalid_token>" http://localhost:8000/studies` returns 401. `curl -X POST http://localhost:8000/auth/token -d "username=admin&password=<demo>"` returns a JWT (routes through gateway to auth service).

---

### Phase C: DICOM Ingest

- [ ] **Unit 5: DICOM SCP Service**

**Goal:** Standalone Python service (not FastAPI) that accepts DICOM C-STORE via pynetdicom on port 11112, writes raw bytes to MinIO `originals/`, upserts a `studies` row at `received` status, and enqueues an `anon_job` to Valkey.

**Requirements:** R4–R7 (DICOM SCP ingest)

**Dependencies:** Unit 1 (studies table), Unit 2 (StudyStatus enum), Unit 4 (Docker Compose patterns)

**Files:**
- Create: `services/dicom_scp/pyproject.toml` (depends on `shared`, `pynetdicom>=3.0.4`, `pydicom>=3.0.2`, `minio`, `redis`)
- Create: `services/dicom_scp/Dockerfile` (multi-stage, follows gateway pattern; CMD runs `python -m services.dicom_scp.main`)
- Create: `services/dicom_scp/__init__.py`
- Create: `services/dicom_scp/main.py` (entry point: build clients, start AE block=True)
- Create: `services/dicom_scp/handler.py` (handle_store function extracted for testability)
- Create: `services/dicom_scp/config.py` (DicomScpSettings: dicom_port, org_id, minio settings, valkey_url, database_url)
- Create: `services/dicom_scp/conftest.py` (sys.path.insert)
- Test: `services/dicom_scp/tests/test_handler.py`
- Modify: `docker-compose.yml` (add dicom-scp service: port 11112, storage + backend + monitoring networks)
- Modify: `.env.example` (DICOM_ORG_ID=demo-org, DICOM_AE_TITLE=DICOM_SCP)

**Approach:**
- `handle_store(event, ctx)` receives the association event. Extracts `StudyInstanceUID` from `event.dataset.StudyInstanceUID` (the `study_id`). Uses `event.encoded_dataset()` for raw bytes — never `event.dataset.save_as()` for the storage path.
- MinIO key: `{org_id}/{study_uid}.dcm`. Upsert `studies` row: `INSERT ... ON CONFLICT (org_id, study_instance_uid) DO UPDATE SET updated_at = now()` — idempotent on duplicate C-STORE.
- Valkey: `LMOVE` (push to `anon_jobs`, push a copy to `anon_jobs_processing` is implicit in the worker pattern — see Unit 7).
- PostgreSQL connection: synchronous `psycopg2` (not asyncpg) — this is a blocking worker, not an async FastAPI app. Add `psycopg2-binary` to pyproject.toml. **Thread safety**: pynetdicom spawns a new OS thread per C-STORE association — `handle_store` is called concurrently. psycopg2 connections are NOT thread-safe to share across threads. Create a new `psycopg2.connect()` call inside each `handle_store()` invocation, or use `psycopg2.pool.ThreadedConnectionPool` (min=2, max=10).
- **File size limit**: Reject oversized files before writing to MinIO. Check `len(event.encoded_dataset())` against a configurable `DICOM_MAX_FILE_MB` (default 500 MB); return `0xA700` if exceeded. Note: pynetdicom has already buffered the entire file in memory before calling the handler — this check does not prevent memory use, it prevents oversized uploads to MinIO storage. For true memory limits, the DICOM SCP's OS-level resources or a future PDU size limit would be needed.
- **Pixel data boundary**: The SCP passes raw bytes to MinIO without decoding pixel data. No downstream service in this demo scope decodes or renders pixel data — anon_engine processes DICOM tags only. Document this explicitly: pixel data is treated as opaque bytes that pass through untouched.
- MinIO write happens before the Valkey push — if MinIO fails, return `0xA700` (Out of Resources). If Valkey push fails after MinIO write, log and return success (file is safe; a reconciliation can re-queue).
- Return `0x0000` on success. Return `0xA700` on resource failure or oversized file. Return `0xC000` on decode failure.
- The service has NO HTTP port. Prometheus metrics are optional for the demo (can be added as a minimal `prometheus_client` HTTP server on port 8006 if desired, but not required to unblock the demo).

**Patterns to follow:**
- `packages/shared/shared/study_status.py` — import `StudyStatus` for the `received` value.
- pynetdicom standalone service pattern from external research (`block=True`, `AllStoragePresentationContexts`, `ALL_TRANSFER_SYNTAXES`).
- `event.encoded_dataset()` for storage bytes.

**Test scenarios:**
- Happy path: `handle_store` with a mock event containing a valid StudyInstanceUID writes the correct MinIO key and returns `0x0000`.
- Happy path: second call with the same StudyInstanceUID (duplicate C-STORE) results in an upsert (no second studies row), MinIO overwrite, returns `0x0000`.
- Error path: MinIO write raises exception → returns `0xA700`, Valkey push is not attempted.
- Error path: `event.encoded_dataset()` raises exception → returns `0xC000`.
- Edge case: `StudyInstanceUID` tag missing from the DICOM dataset → handler generates a fallback UUID and logs a warning rather than crashing.
- Integration: start the SCP against a real MinIO and Valkey instance; send a DICOM file using `pynetdicom`'s `StoreSCU` in test code; verify the file appears in MinIO and the job appears in Valkey.

**Verification:** `uv run pytest services/dicom_scp/ -v` passes. `docker compose up dicom-scp` starts cleanly. Running `storescu localhost 11112 sample.dcm` produces a file in MinIO `originals/` bucket and a row in the `studies` table.

---

### Phase D: Processing Pipeline

- [ ] **Unit 6: Secure Ledger Service**

**Goal:** FastAPI service on port 8004 that stores and retrieves encrypted PHI↔alias_id mappings using AES-256-GCM. Internal-only endpoints (not exposed on the `frontend` network).

**Requirements:** R15–R17 (AES-256-GCM, store/lookup REST API)

**Dependencies:** Unit 1 (alias_mappings table), Unit 2 (crypto.py utilities), Unit 4 (app factory pattern)

**Files:**
- Create: `services/secure_ledger/pyproject.toml`
- Create: `services/secure_ledger/Dockerfile`
- Create: `services/secure_ledger/app/main.py`
- Create: `services/secure_ledger/app/config.py` (LedgerSettings: database_url, org_key env var per org)
- Create: `services/secure_ledger/app/routers/internal.py` (`POST /internal/ledger/store`, `GET /internal/ledger/{org_id}/{alias_id}`)
- Create: `services/secure_ledger/app/routers/health.py`
- Create: `services/secure_ledger/conftest.py`
- Test: `services/secure_ledger/tests/test_ledger.py`
- Modify: `docker-compose.yml` (add secure-ledger service: port 8004, backend + monitoring networks only — NOT on frontend)
- Modify: `.env.example` (LEDGER_ORG_KEY_DEMO_ORG: base64-encoded 32-byte random key)

**Approach:**
- `POST /internal/ledger/store` body: `{alias_id: UUID, org_id: str, phi_payload: dict}`. Encrypts `json.dumps(phi_payload).encode()` with `crypto.encrypt_phi(plaintext, org_key)`. Stores `(alias_id, org_id, ciphertext, nonce)` in `alias_mappings`. Returns 201.
- `GET /internal/ledger/{org_id}/{alias_id}` decrypts and returns `phi_payload` as JSON.
- Org key loaded from env var `LEDGER_ORG_KEY_{ORG_ID.upper()}` — e.g., `LEDGER_ORG_KEY_DEMO_ORG`. Unknown org_id returns 404. Malformed key (wrong length) raises 500 at startup (fail-fast).
- No auth on internal endpoints — the `backend` network's `internal: true` flag is the only isolation layer for demo scope. A `X-Internal-Secret` header can be added in Phase 11.
- Database: asyncpg (same as gateway pattern). Connection pool initialized in lifespan.

**Patterns to follow:**
- `services/gateway/app/main.py` — lifespan for asyncpg pool, `create_app()` factory.
- `packages/shared/shared/crypto.py` — encrypt/decrypt utilities.

**Test scenarios:**
- Happy path: `POST /store` then `GET /lookup` for the same `alias_id` returns the original `phi_payload`.
- Error path: `GET /lookup` for nonexistent `alias_id` returns 404.
- Error path: `GET /lookup` for wrong `org_id` (alias exists but under different org) returns 404, not the other org's data.
- Edge case: `phi_payload` with non-ASCII characters (patient names with accents, kanji) round-trips correctly after JSON encode/decode.
- Security: decryption with the correct key succeeds; any bit-flip in ciphertext raises `InvalidTag` (not silently returns garbage).

**Verification:** `uv run pytest services/secure_ledger/ -v` passes. Service starts in Docker Compose and accepts internal requests from the Anon Engine container.

---

- [ ] **Unit 7: Anonymisation Engine Worker**

**Goal:** BRPOP worker that consumes `anon_jobs`, fetches DICOM from MinIO, strips 35 PHI tags, generates an `alias_id`, writes anonymised DICOM to MinIO, calls the Secure Ledger, and updates the studies table status.

**Requirements:** R8–R14 (anonymisation engine)

**Dependencies:** Units 1, 2, 5 (SCP enqueues jobs), Unit 6 (Ledger service available)

**Files:**
- Create: `services/anon_engine/pyproject.toml` (depends on `shared`, `pydicom>=3.0.2`, `minio`, `redis`, `psycopg2-binary`, `httpx`)
- Create: `services/anon_engine/Dockerfile`
- Create: `services/anon_engine/__init__.py`
- Create: `services/anon_engine/main.py` (BRPOP loop with `LMOVE` pattern)
- Create: `services/anon_engine/anonymise.py` (`anonymise()` function)
- Create: `services/anon_engine/ledger_client.py` (HTTP client for Secure Ledger internal API)
- Create: `services/anon_engine/config.py`
- Create: `services/anon_engine/conftest.py`
- Test: `services/anon_engine/tests/test_anonymise.py`
- Modify: `docker-compose.yml` (add anon-engine service: storage + backend + monitoring networks, depends on minio, valkey, db-ledger, secure-ledger)
- Modify: `infra/prometheus/prometheus.yml` (uncomment anon-engine stub)

**Approach:**
- **Atomic job pickup**: Use `BLMOVE("anon_jobs", "anon_jobs_processing", timeout=0, src="LEFT", dest="RIGHT")` as a single atomic operation. This eliminates the crash window between BRPOP and LPUSH. The return value is the raw bytes/string received — store it as-is and pass the exact same value to `LREM anon_jobs_processing 1 <raw_value>` on success. Never re-serialize to JSON before LREM — key ordering changes will cause 0 matches.
- **Startup orphan recovery**: On process startup (before the first `BLMOVE`), read `LRANGE anon_jobs_processing 0 -1`. For each entry, query `studies.status` from the DB. If status is already `anonymised` or later: the job completed but LREM did not fire — delete from processing queue (`LREM 1 <value>`). If status is `anonymising` or `received`: the job was interrupted — push back to `anon_jobs` head (`LPUSH`). This prevents both duplicate processing and permanent job loss on restart.
- **`depends_on` for healthchecks**: The `anon-engine` service in docker-compose must use `condition: service_healthy` for `secure-ledger` (which requires a `/health/ready` healthcheck on that service). Do not start processing jobs until the Ledger's DB pool is confirmed ready.
- Update `studies.status = "anonymising" WHERE status = 'received'` (conditional). Process. On success: update to `status = "anonymised" WHERE status = 'anonymising'`. `LREM` processing queue. On failure: leave in processing queue; status stays `anonymising` (visible to operators).
- `anonymise(raw_bytes, alias_patient_id, alias_study_uid)`: implements the `ds.walk(_remove_phi_callback)` pattern covering the PS3.15 E.1 Safe Harbor tag list. Always calls `ds.remove_private_tags()`. Replaces UIDs with consistent aliases (not random — the same `alias_study_uid` must be used for all series in the same study). Returns anonymised bytes.
- `alias_id = uuid.uuid4()` generated per study (not per instance). Stored as a private DICOM tag `(0009, 0010)` with block `"DICOM_PLATFORM"` so it survives the anonymisation and can be read by the third party. **Critical ordering constraint**: `ds.remove_private_tags()` removes ALL odd-group tags including (0009,0010). The private alias_id tag MUST be embedded **after** `ds.remove_private_tags()` completes — not before. Sequence: (1) `ds.walk(_remove_phi_callback)`, (2) `ds.remove_private_tags()`, (3) embed `alias_id` tag, (4) `save_as()`.
- SHA-256: `hashlib.sha256(raw_bytes).hexdigest()` for `sha256_original`; same for anonymised bytes as `sha256_anonymised`. Stored in the `studies` row.
- Ledger call: `POST http://secure-ledger:8004/internal/ledger/store` with the PHI tags dict (patient name, DOB, MRN, etc. extracted BEFORE stripping).
- Update `studies.status = "anonymised"` and set `alias_id` only after MinIO write AND Ledger write both succeed. Partial success (MinIO success, Ledger fail) should leave status as `"anonymising"` for manual recovery.

**Execution note:** Write the `anonymise()` function test-first with a real DICOM test file. This is the highest-risk function in the demo — incorrect tag stripping would expose PHI in the demo.

**Patterns to follow:**
- `packages/shared/shared/study_status.py` — import enum values.
- pydicom anonymisation pattern from external research.

**Test scenarios:**
- Happy path: `anonymise()` on a sample DICOM file returns bytes where `PatientName`, `PatientID`, `PatientBirthDate` tags are absent.
- Happy path: all 35 PS3.15 E.1 tags are verified absent in the output.
- Happy path: `ds.remove_private_tags()` — all odd-group tags are absent in output.
- Happy path: `StudyInstanceUID` in anonymised file equals `alias_study_uid` (not the original UID).
- Edge case: input DICOM missing a PHI tag (e.g., no `PatientBirthDate`) — no `KeyError`, function continues.
- Edge case: DICOM with sequences containing PHI tags (e.g., `RequestAttributesSequence`) — tags inside sequences are removed (tests `ds.walk()` recursion).
- Integration: full job pipeline — pop job from Valkey, fetch from MinIO, anonymise, verify output in MinIO `anonymised/` bucket, verify Ledger entry, verify `studies.status = "anonymised"`.

**Verification:** `uv run pytest services/anon_engine/ -v` passes. Sending a DICOM file via storescu results in a file appearing in MinIO `anonymised/` with no detectable PHI tags when opened with a DICOM viewer (e.g., `dcm4che dcmdump`).

---

### Phase E: REST API Surface

- [x] **Unit 8: Gateway REST API Endpoints (Studies)**

**Goal:** Implement R18–R21 on the Gateway: studies list, study detail, anonymised file download, restore upload.

**Requirements:** R18–R21 (REST API), R33–R35 (dashboard data source)

**Dependencies:** Units 1, 4, 6, 7 (database and anonymised files exist to serve)

**Files:**
- Modify: `services/gateway/app/routers/studies.py` (replace 501 stubs with real implementations)
- Create: `services/gateway/app/db.py` (asyncpg pool factory for the gateway's connection to db-ledger)
- Create: `services/gateway/app/minio_client.py` (MinIO client factory for gateway)
- Modify: `services/gateway/app/main.py` (init db pool and MinIO client in lifespan)
- Modify: `services/gateway/app/config.py` (add MINIO_ENDPOINT, MINIO_ACCESS_KEY, MINIO_SECRET_KEY fields)
- Modify: `docker-compose.yml` (add MINIO_ENDPOINT, MINIO_ACCESS_KEY, MINIO_SECRET_KEY to gateway env)
- Test: `services/gateway/tests/test_studies.py`

**Approach:**
- `GET /studies`: queries `studies` table scoped by `org_id` from JWT. Paginated: `?page=1&limit=20` with defaults. **Response schema projects `alias_id` only — `study_instance_uid` (StudyInstanceUID) is never returned in any API response.** Returns `[{alias_id, status, created_at, updated_at}]`.
- `GET /studies/{alias_id}`: queries by `alias_id` + `org_id` (prevents cross-org access — returns 404 not 403, preventing existence disclosure). Returns `{alias_id, status, sha256_anonymised, sha256_restored, created_at, updated_at}`. No `study_instance_uid` in response.
- `GET /studies/{alias_id}/anonymised`: verifies `org_id` ownership, fetches from MinIO `anonymised/{org_id}/{alias_id}.dcm`. Returns `StreamingResponse` with `Content-Type: application/dicom`, `Content-Disposition: attachment; filename="{alias_id}.dcm"`. **Delivery confirmation**: updates `studies.status = "delivered" WHERE status = 'anonymised'` using a FastAPI `BackgroundTask` that fires after the response is fully sent — not before streaming begins, not before streaming completes synchronously. The endpoint serves the file regardless of current status (re-downloads after `delivered` are allowed; the WHERE guard makes the status update idempotent).
- `POST /studies/{alias_id}/restore`: multipart form with `file` field. Validates `org_id` ownership. Validates `status IN ('anonymised', 'delivered')` — returns 409 if study is not yet anonymised. Writes to MinIO `processed/{org_id}/{alias_id}/{original_filename}`. Updates `studies.status = "restoring" WHERE status IN ('anonymised', 'delivered')`. Enqueues `restore_job` to Valkey: `{org_id, alias_id, s3_key, actor: current_user["sub"]}`. Returns 202.
- All error responses: `{"error": {"code": "...", "message": "..."}}` structure for R35.

**Test scenarios:**
- Happy path: `GET /studies` with valid JWT returns paginated list — response contains `alias_id` but NOT `study_instance_uid`.
- Security: `GET /studies/{alias_id}` where `alias_id` belongs to a different `org_id` returns 404 (not 403).
- Happy path: `GET /studies/{alias_id}/anonymised` returns streaming DICOM bytes with correct `Content-Disposition: attachment; filename="{alias_id}.dcm"` header.
- Happy path: `GET /studies/{alias_id}/anonymised` triggers a background task that transitions status to `"delivered"` (verify via subsequent `GET /studies/{alias_id}`).
- Happy path: second download of the same study (status already `"delivered"`) succeeds and returns the file without error.
- Happy path: `POST /studies/{alias_id}/restore` returns 202, study status transitions to `"restoring"`, job appears in Valkey with `actor` field set.
- Error path: `POST /studies/{alias_id}/restore` for a study in `"received"` status returns 409 Conflict.
- Error path: `POST /studies/{alias_id}/restore` for a study in `"anonymising"` status returns 409 Conflict.
- Error path: `GET /studies/{alias_id}` with no Authorization header returns 401.

**Verification:** `uv run pytest services/gateway/tests/test_studies.py -v` passes. End-to-end: after storescu + anon engine, `curl -H "Authorization: Bearer ..." http://localhost:8000/studies` returns the study with `status: "anonymised"`.

---

### Phase F: Restore Engine

- [ ] **Unit 9: Restore Engine Worker**

**Goal:** BRPOP worker that consumes `restore_jobs`, fetches processed DICOM from MinIO, re-injects original PHI tags from the Secure Ledger, writes the restored file, and updates study status to `"restored"`.

**Requirements:** R22–R27 (restore engine)

**Dependencies:** Units 2, 6, 8, 10 (Ledger available, processed file in MinIO after REST upload; Unit 10 Audit Log service must exist as Restore Engine posts events to it)

**Files:**
- Create: `services/restore_engine/pyproject.toml`
- Create: `services/restore_engine/Dockerfile`
- Create: `services/restore_engine/__init__.py`
- Create: `services/restore_engine/main.py` (BRPOP loop, LMOVE pattern)
- Create: `services/restore_engine/restore.py` (`restore_phi()` function)
- Create: `services/restore_engine/ledger_client.py` (reuse same pattern as anon_engine)
- Create: `services/restore_engine/config.py`
- Create: `services/restore_engine/conftest.py`
- Test: `services/restore_engine/tests/test_restore.py`
- Modify: `docker-compose.yml` (add restore-engine service)
- Modify: `infra/prometheus/prometheus.yml` (uncomment restore-engine stub)

**Approach:**
- **Atomic job pickup**: `BLMOVE("restore_jobs", "restore_jobs_processing", timeout=0, src="LEFT", dest="RIGHT")` — same pattern as Anon Engine. Store raw return value for `LREM` on success.
- **Startup orphan recovery**: On process startup, scan `restore_jobs_processing`. Cross-check `studies.status`: if `restored`, delete from processing queue; if `restoring`, re-enqueue to `restore_jobs`.
- `restore_phi(processed_bytes, phi_tags: dict) -> bytes`: reads processed DICOM with `pydicom.dcmread(BytesIO(processed_bytes))`. Re-injects PHI by setting DICOM dataset attributes from `phi_tags` dict. Writes back with `save_as(buf, enforce_file_format=True)`.
- SHA-256: compute `sha256_restored = hashlib.sha256(restored_bytes).hexdigest()`. Log both `sha256_restored` and `sha256_original` (from the studies row) as structured log fields. Do not fail on mismatch — R27 requires a warning only. Note: a binary mismatch is expected since PHI tags were re-injected; the log entry is for auditability only.
- MinIO write key: `processed/{org_id}/{alias_id}/restored_{original_filename}` where `original_filename` is parsed from the `s3_key` field in the `restore_job` payload.
- Update `studies.status = "restored" WHERE status = 'restoring'` and set `sha256_restored` only after MinIO write succeeds. `LREM` processing queue.
- Audit log event: append `{event_type: "study_restored", org_id, alias_id, actor, outcome: "success", metadata: {sha256_restored}}` via HTTP to the Audit Log service.

**Test scenarios:**
- Happy path: `restore_phi()` on an anonymised DICOM file + a `phi_tags` dict re-injects `PatientName` correctly and the result is a valid DICOM file.
- Happy path: restored DICOM opened with pydicom shows original PHI values.
- Edge case: `phi_tags` dict has a key that maps to a DICOM tag not present in the processed file — tag is added (not a crash).
- Integration: full restore job pipeline — upload processed file via POST /restore, verify restore_jobs queue, BRPOP, verify restored file in MinIO `processed/`, verify `studies.status = "restored"`.
- Verification of SHA-256 logging: log output contains both `sha256_restored` and `sha256_original` fields (use structlog binding).

**Verification:** After a full round-trip (C-STORE → anonymise → download → upload processed → restore), the file in MinIO `processed/.../restored_...` opens in a DICOM viewer showing the original patient name.

---

### Phase G: Audit Log Service

- [ ] **Unit 10: Audit Log Service**

**Goal:** FastAPI service on port 8005 that accepts append-only audit event writes and exposes a read endpoint queryable by org_id. Used by all engine workers and visible in the dashboard.

**Requirements:** R28–R30 (audit log)

**Dependencies:** Unit 1 (audit_events table in db-audit), Unit 4 (app factory pattern)

**Files:**
- Create: `services/audit_log/pyproject.toml`
- Create: `services/audit_log/Dockerfile`
- Create: `services/audit_log/app/main.py`
- Create: `services/audit_log/app/config.py` (AuditSettings: database_url for db-audit)
- Create: `services/audit_log/app/routers/events.py` (`POST /internal/events`, `GET /internal/events?org_id=&limit=&offset=`)
- Create: `services/audit_log/app/routers/health.py`
- Create: `services/audit_log/conftest.py`
- Test: `services/audit_log/tests/test_events.py`
- Modify: `docker-compose.yml` (add audit-log service: port 8005, backend + monitoring networks, connects to db-audit)
- Modify: `infra/prometheus/prometheus.yml` (uncomment audit-log stub)
- Modify: `services/gateway/app/routers/audit.py` (new file — `GET /audit-events` reverse-proxy to audit-log internal API; response schema strips `study_instance_uid` before returning to client)

**Approach:**
- `POST /internal/events` body: `{event_type, org_id, study_instance_uid, alias_id, actor, outcome, metadata}`. Inserts into `audit_events`. Returns 201 with the created event id.
- `GET /internal/events?org_id=demo-org&limit=50&offset=0` returns paginated events ordered by `created_at DESC`.
- No authentication on internal endpoints for demo scope (same as Secure Ledger).
- Append-only: no DELETE or PATCH endpoints. The gateway exposes a filtered read endpoint to the dashboard at `GET /audit-events?org_id=...` which proxies to this internal API via `services/gateway/app/routers/audit.py`. **PHI guard**: the gateway audit proxy response schema must project only `{id, event_type, org_id, alias_id, actor, outcome, created_at, metadata}` — the `study_instance_uid` column from `audit_events` must be excluded before the response reaches the browser. StudyInstanceUID is a PHI-correlatable identifier and must never appear in any client-facing API response.

**Test scenarios:**
- Happy path: `POST /internal/events` returns 201; `GET /internal/events?org_id=demo-org` returns the event.
- Edge case: `POST /internal/events` with only required fields (optional fields absent) succeeds.
- Security: no DELETE or UPDATE endpoints exist (verify 405 response).
- Happy path: pagination — `?limit=2&offset=0` returns first 2 events; `?limit=2&offset=2` returns next 2.

**Verification:** `uv run pytest services/audit_log/ -v` passes. Audit events are visible in the Admin Dashboard after the end-to-end demo flow.

---

### Phase H: Admin Dashboard

- [ ] **Unit 11: Next.js Admin Dashboard**

**Goal:** Next.js 15 (App Router) SPA served on port 3001. Login screen, studies list with real-time SWR polling, study detail view, audit log viewer, compliance badge strip.

**Requirements:** R31–R37 (admin dashboard)

**Dependencies:** Units 3–8, 10 (all API endpoints must exist)

**Files:**
- Create: `services/dashboard/` (Next.js project root — `npx create-next-app@15 dashboard --typescript --tailwind --app --src-dir`)
- Create: `services/dashboard/src/lib/auth-token.ts` (module-level in-memory token store)
- Create: `services/dashboard/src/lib/api-client.ts` (apiFetch: attaches Bearer token)
- Create: `services/dashboard/src/contexts/auth-context.tsx` (AuthProvider, useAuth hook)
- Create: `services/dashboard/src/app/login/page.tsx`
- Create: `services/dashboard/src/app/(protected)/layout.tsx` (auth guard: redirect to /login if not authenticated)
- Create: `services/dashboard/src/app/(protected)/studies/page.tsx` (studies list, SWR poll)
- Create: `services/dashboard/src/app/(protected)/studies/[aliasId]/page.tsx` (study detail, pipeline status)
- Create: `services/dashboard/src/app/(protected)/audit/page.tsx` (audit log viewer)
- Create: `services/dashboard/src/components/StatusBadge.tsx` (colored Badge per StudyStatus)
- Create: `services/dashboard/src/components/ComplianceBadgeStrip.tsx` (HIPAA · GDPR · DPDP · IT Act, with tooltip per badge)
- Create: `services/dashboard/src/components/PipelineProgress.tsx` (visual pipeline: Received → ... → Restored)
- Create: `services/dashboard/Dockerfile` (node:22-alpine, `npm run build`, `npm start` on port 3001)
- Modify: `docker-compose.yml` (add dashboard service: port 3001, frontend network)
- Modify: `.env.example` (NEXT_PUBLIC_API_URL=http://localhost:8000)

**Approach:**
- shadcn/ui init after `create-next-app`. Components: `Table`, `Badge`, `Card`, `Button`, `Input`, `Tooltip`, `Sheet`.
- **Login page UX**: Form with "DICOM Platform" heading, username + password fields, "Sign in" button. Loading state: button shows spinner + disabled while POST is in-flight. Error state: 401 response shows red "Invalid credentials" text below the form. Network error (API unreachable) shows "Unable to connect — is the server running?". No branding beyond the product name for demo scope.
- Login page: `POST` to `${NEXT_PUBLIC_API_URL}/auth/token` with form-encoded credentials. On success: call `authToken.set(token)` and `router.push("/studies")`.
- Auth guard `(protected)/layout.tsx`: `const { isAuthenticated } = useAuth()`. If not authenticated, `redirect("/login")`. Wraps all protected pages.
- **Studies list error states**: SWR `onError` callback: if status 401, clear token and redirect to login. If network error or 5xx, show a non-blocking amber banner "Unable to refresh study data — retrying…" (SWR retries automatically). Never show a blank screen.
- Studies list: `useSWR("/studies", fetcher, { refreshInterval: 5000, revalidateOnFocus: true })`. Render `<Table>` with `StatusBadge` per row. Show a spinner on rows with non-terminal status. **Stop polling only when all visible rows are in `restored` status** — `anonymised` and `delivered` are intermediate, not terminal. Polling must continue through them.
- **PipelineProgress stuck state**: If `updated_at` is >60 seconds ago and status is in a non-terminal, non-received state (`anonymising`, `restoring`), show an amber "Delayed" label beside the active step circle. This prevents an eternal spinner looking like a code bug during the demo. The threshold (60s) should be configurable as a constant.
- Study detail: pipeline progress component showing 6 steps (received → anonymising → anonymised → delivered → restoring → restored) with filled/empty circles + stuck state. **Restore upload form UX**: file input labeled "Upload processed DICOM (.dcm)", accept `.dcm` only, "Upload & Restore" button. On submit: button shows spinner + disabled. On 202: show green "Restore started" inline message, disable form. On 409: show "Study is not yet anonymised — cannot restore". On 5xx: show "Upload failed — please try again". Download button for anonymised file; on click, trigger browser download via `<a href="...">` with the bearer token in the fetch.
- Audit log: `useSWR("/audit-events", fetcher)` with basic pagination. `<Table>` with `event_type`, `created_at`, `actor`, `outcome` columns.
- **Compliance badge strip**: `HIPAA`, `GDPR`, `DPDP 2023`, `IT Act 2000` as `<Badge>` components in the dashboard header. Each badge shows the acronym in bold with a smaller sub-label below it (e.g., "HIPAA" / "Health Data Privacy"). Wrap each in `<Tooltip>` for a one-sentence description. The sub-labels must be visible without hover — the executive buyer may not interact with them, and the value must be clear in a screenshot or recording.
- `NEXT_PUBLIC_API_URL` is injected at **build time** (not runtime) — Next.js bakes `NEXT_PUBLIC_*` vars into the client bundle during `npm run build`. The Dockerfile must declare `ARG NEXT_PUBLIC_API_URL=http://localhost:8000` and `ENV NEXT_PUBLIC_API_URL=$NEXT_PUBLIC_API_URL` before the `RUN npm run build` step. The `docker-compose.yml` dashboard service must pass `build.args.NEXT_PUBLIC_API_URL`. Default `http://localhost:8000` is correct for the demo (browser → host → gateway). The dashboard makes all requests from the browser (client-side only, `'use client'`).

**Patterns to follow:**
- `services/gateway/app/` — service structure analogy (separate config, separate concerns).
- External research: in-memory JWT pattern, SWR polling, App Router auth guard layout.

**Test scenarios (where testable without a full Playwright setup):**
- Happy path: `authToken.set("abc")` + `authToken.get()` returns `"abc"`. `authToken.clear()` returns `null`.
- Happy path: `apiFetch` with a set token sends `Authorization: Bearer abc` header.
- Happy path: `StatusBadge` renders correct color class for each `StudyStatus` value.
- Happy path: `ComplianceBadgeStrip` renders all four badge labels AND four visible sub-labels (without requiring hover).
- Happy path: `PipelineProgress` with `status="anonymising"` and `updatedAt` > 60s ago renders the "Delayed" amber label.
- Happy path: `PipelineProgress` with `status="anonymising"` and recent `updatedAt` renders the normal spinner with no "Delayed" label.
- Integration: login → study list page shows "Loading..." then the study table. (manual verification during demo prep)
- Error path (manual): API unreachable — login page shows connection error, not blank page. Studies list shows amber banner, not blank screen.

**Verification:** `docker compose up dashboard` starts cleanly. Navigating to `http://localhost:3001` in a browser shows the login screen. Logging in with demo credentials shows the studies list. Sending a DICOM file via storescu causes a new row to appear in the studies list within 5 seconds.

---

### Phase I: Integration and Demo Readiness

- [x] **Unit 12a: Docker Compose Finalization + Pre-Demo Smoke Test**

**Goal:** Wire all 8 new services into `docker-compose.yml`, complete `.env.example`, add `demo-reset` Makefile target, and verify the full stack comes up healthy and passes a pre-demo smoke test checklist.

**Requirements:** R38 (demo stack)

**Dependencies:** All previous units (all services must be implemented before wiring)

**Files:**
- Modify: `docker-compose.yml` (final state with all services, correct network assignments, healthchecks, depends_on)
- Modify: `.env.example` (all env vars for all services)
- Modify: `Makefile` (add `demo-reset` target: `make destroy FORCE=1 && make up`)

**Approach:**
- Complete `.env.example` additions:
  ```
  JWT_SECRET=<openssl rand -hex 32>
  AUTH_ADMIN_PASSWORD_HASH=<pwdlib hash of demo password>
  AUTH_READONLY_PASSWORD_HASH=<pwdlib hash of demo password>
  LEDGER_ORG_KEY_DEMO_ORG=<base64 of 32 random bytes>
  DICOM_ORG_ID=demo-org
  DICOM_AE_TITLE=DICOM_SCP
  FRONTEND_ORIGIN=http://localhost:3001
  NEXT_PUBLIC_API_URL=http://localhost:8000
  ```
- `docker-compose.yml` `depends_on` for new services:
  - `auth`: no deps (stateless)
  - `dicom-scp`: minio (healthy), valkey (healthy), db-ledger (healthy)
  - `anon-engine`: minio (healthy), valkey (healthy), db-ledger (healthy), secure-ledger (started)
  - `secure-ledger`: db-ledger (healthy)
  - `restore-engine`: minio (healthy), valkey (healthy), db-ledger (healthy), secure-ledger (started), audit-log (started)
  - `audit-log`: db-audit (healthy)
  - `dashboard`: gateway (started)

**Pre-demo smoke test checklist** (run before every demo session, document in unit verification):
- [ ] `make demo-reset` completes with all services healthy within 90 seconds
- [ ] `curl http://localhost:8000/health/live` returns 200
- [ ] `curl http://localhost:3001` returns 200 (login page loads)
- [ ] `storescu localhost 11112 sample.dcm` exits 0; study row appears in `studies` table with `status = "received"` within 5 seconds
- [ ] Study row transitions to `status = "anonymised"` within 15 seconds
- [ ] `curl -H "Authorization: Bearer <admin_token>" http://localhost:8000/studies` returns the study with `alias_id` populated
- [ ] Anonymised DICOM downloadable via `GET /studies/{alias_id}/anonymised`
- [ ] PHI-diff check: `dcmdump original.dcm | grep -i patientname` shows PHI; same command on the downloaded anonymised file shows no PatientName tag (or empty value)
- [ ] `POST /studies/{alias_id}/restore` with multipart upload returns 202; status transitions to `"restoring"` then `"restored"` within 30 seconds
- [ ] Audit events appear in dashboard audit viewer

**Test scenarios:**
- Integration: `make destroy FORCE=1 && make up` brings up all services healthy within 90 seconds.
- Smoke test: `make test` passes (all unit tests across packages/ and services/).

**Verification:** All pre-demo smoke test checklist items pass on a clean environment.

---

- [x] **Unit 12b: Demo Runbook + Sample DICOM Setup**

**Goal:** Write the `DEMO_RUNBOOK.md` with exact presenter script (what to type, what to say, what the audience should see), sample DICOM setup instructions, and troubleshooting guide.

**Requirements:** R38–R39 (demo runbook, sample DICOMs)

**Dependencies:** Unit 12a (stack must be fully verified before scripting the runbook)

**Files:**
- Create: `docs/demo/DEMO_RUNBOOK.md` (step-by-step demo script with exact commands)
- Create: `docs/demo/README.md` (sample DICOM download instructions — dcm4che test files or TCIA)

**Approach:**
- **Runbook sections:**
  1. **Prerequisites** — Docker Desktop, dcm4che `storescu` CLI or Orthanc Docker image, `curl`, `jq`. Include exact install commands.
  2. **Setup** — `git clone`, `cp .env.example .env`, populate secrets with provided one-liners, `make up`. Expected output.
  3. **Pre-demo smoke test** — run the checklist from Unit 12a. DO NOT skip this before a live demo.
  4. **Demo script** — one section per audience segment:
     - *PACS team segment*: exact `storescu` command, show file in MinIO console (port 9001), show `status = "received"` in dashboard transitioning to `"anonymised"`. **PHI-diff "money shot"**: `dcmdump <original.dcm> | grep -i patientname` vs `dcmdump <downloaded_anonymised.dcm> | grep -i patientname` — show the output side by side. Script what to say: "Here is the original file with the patient name. Here is the anonymised version with all PHI tags stripped."
     - *Executive segment*: open dashboard, log in as `admin`, walk through studies list, pipeline status transitions, download anonymised file, upload "processed" file (note: in the demo this is the anonymised file re-uploaded to simulate the AI vendor return — the presenter says: "In production, this would be the file returned by the AI vendor after processing; for the demo we're using the anonymised file to demonstrate the restore mechanism"), watch status reach `"restored"`, scroll audit log, point out compliance badges.
  5. **Troubleshooting** — common failure modes: job stuck in queue (check `docker compose logs anon-engine`), status not updating in dashboard (check SWR polling, browser console), gateway CORS error (check `FRONTEND_ORIGIN` env var), dashboard blank on startup (check `NEXT_PUBLIC_API_URL`).
- **Sample DICOM**: document download of dcm4che test DICOM files from dcm4che GitHub releases (public domain, no PHI). Provide the exact download URL and the verification step (`dcmdump sample.dcm | grep PatientName` should show empty or no tag).
- **SHA-256 note for presenter**: The restored file will have a different SHA-256 from the original because PHI tags were re-injected (more bytes). This is expected and correct — the platform logs both checksums for auditability. Brief the presenter so they don't interpret the mismatch as a data integrity failure.

**Test scenarios:**
- Rehearsal: a team member who did not write the code follows the runbook from start to finish and completes the demo flow without external help.
- PHI-diff verification: `dcmdump` on the anonymised file shows no patient-identifying tags in the PS3.15 E.1 list.

**Verification:** DEMO_RUNBOOK.md can be followed by someone who has never seen the codebase. The PHI-diff "money shot" step produces visible, convincing output.

---

## System-Wide Impact

- **Interaction graph**: All engine workers (anon-engine, restore-engine) communicate with secure-ledger and audit-log via internal HTTP — both must be started before workers process any jobs. The `depends_on` in docker-compose handles ordering; the workers should implement retry on startup (brief backoff before first BRPOP) to handle partial startup.
- **Error propagation**: Worker crashes leave jobs in `anon_jobs_processing` / `restore_jobs_processing`. On worker restart, the startup orphan recovery probe (defined in Units 7 and 9) scans both queues, cross-checks `studies.status` in the DB, and either re-enqueues or deletes each entry. This logic runs before the first `BLMOVE` — not as an afterthought. The `depends_on: condition: service_healthy` on `secure-ledger` and `audit-log` ensures the probe runs only when downstream services are accepting connections.
- **State lifecycle risks**: The `studies` table is the single source of truth for pipeline status. If two services write conflicting status values concurrently (e.g., duplicate C-STORE fires two anon_jobs), the upsert-on-ingest + `UPDATE WHERE status = 'anonymising'` guards prevent most conflicts. The `updated_at` trigger provides a last-write-wins timestamp.
- **API surface parity**: The `GET /audit-events` endpoint on the gateway proxies to the audit-log internal API. The audit-log internal API must accept the same org_id claim that the gateway extracts from the JWT.
- **Integration coverage**: Unit tests alone will not prove the full Valkey LMOVE → worker BRPOP → MinIO read → anonymise → MinIO write → Ledger store → DB update chain. The demo runbook rehearsal IS the integration test for this plan.
- **CORS and credentials**: `allow_credentials=True` on the gateway CORS config requires that all non-preflight DICOM download requests from the browser include `credentials: 'include'` in the fetch. The `apiFetch` function in the dashboard must include `credentials: 'include'` for the download endpoint to work cross-origin.
- **Unchanged invariants**: The existing gateway health endpoints (`/health/live`, `/health/ready`) and Prometheus `/metrics` endpoint are not changed by this plan. Prometheus scrape jobs for all new services follow the existing prometheus.yml stub pattern — uncomment the relevant stub entries.

## Risks & Dependencies

| Risk | Mitigation |
|------|------------|
| pynetdicom `block=True` container does not handle SIGTERM cleanly on `docker stop` | pynetdicom 3.0.4 catches SIGTERM in its server loop; verify with `docker stop` during smoke testing. If needed, add explicit `signal.signal(SIGTERM, handler)` in main.py. |
| DICOM test file contains unexpected encoding (e.g., JPEG 2000, RLE) that pydicom cannot re-encode | Use `enforce_file_format=True` in `save_as()` and test with the dcm4che sample set before the demo. Add a fallback: if `save_as()` raises `NotImplementedError`, log and return `0xC000` from the SCP handler. |
| AES-256-GCM nonce reuse across restarts (same nonce + key = broken encryption) | `AESGCM` from `cryptography` generates a fresh random 12-byte nonce per encryption call when using `os.urandom(12)`. Verify this in the crypto.py implementation. |
| Anon Engine processes the same DICOM twice (duplicate job from duplicate C-STORE) | Upsert on `studies` table + idempotent MinIO write (same key = overwrite) + `LREM` after success. Conditional `UPDATE WHERE status = 'received'` prevents status regression if second job fires while first is in-flight. |
| Next.js build fails in Docker due to missing env vars at build time | `NEXT_PUBLIC_API_URL` is a build-time var — must be set in the Dockerfile `ARG`/`ENV` or in docker-compose `build.args`. Confirm Next.js `next.config.ts` does not use server-only env vars in client components. |
| Dashboard shows stale status if worker updates DB after dashboard polls | SWR `refreshInterval: 5000` means max staleness is 5 seconds. For the demo this is acceptable and visible. If the demo needs faster transition, reduce to 2 seconds. |
| Demo DICOM files: dcm4che test set may not include all DICOM modalities needed for a compelling demo | Download and test with the dcm4che sample files before the demo. If CT/MR samples are needed, the TCIA public dataset provides de-identified CT series. |

## Documentation / Operational Notes

- `docs/demo/DEMO_RUNBOOK.md` is the primary operational artifact for this plan. It must be written and rehearsed before the client demo.
- `make demo-reset` target (`make destroy FORCE=1 && make up`) allows the presenter to reset the entire demo environment to a clean state between demo runs.
- All new services follow the existing Makefile test target (`uv run pytest packages/ services/ -v`) — no changes to the test command needed.
- The `.env.example` must be kept in sync with `docker-compose.yml` env blocks. Regenerating demo secrets: `openssl rand -hex 32` for `JWT_SECRET`, `python -c "import base64,os; print(base64.b64encode(os.urandom(32)).decode())"` for `LEDGER_ORG_KEY_DEMO_ORG`.

## Sources & References

- **Origin document:** [docs/brainstorms/2026-03-31-client-demo-requirements.md](docs/brainstorms/2026-03-31-client-demo-requirements.md)
- **Full implementation requirements:** [docs/brainstorms/2026-03-28-dicom-saas-implementation-requirements.md](docs/brainstorms/2026-03-28-dicom-saas-implementation-requirements.md)
- **Phase 1 plan:** [docs/plans/2026-03-30-001-feat-dicom-saas-phase1-infrastructure-foundation-plan.md](docs/plans/2026-03-30-001-feat-dicom-saas-phase1-infrastructure-foundation-plan.md)
- **Institutional learning — Docker Compose healthchecks:** [docs/solutions/build-errors/docker-compose-healthcheck-postgres-minio-2026-03-31.md](docs/solutions/build-errors/docker-compose-healthcheck-postgres-minio-2026-03-31.md)
- **Institutional learning — uv workspace pytest:** [docs/solutions/test-failures/uv-workspace-pytest-fastapi-asgi-lifespan-2026-03-31.md](docs/solutions/test-failures/uv-workspace-pytest-fastapi-asgi-lifespan-2026-03-31.md)
- **pynetdicom docs:** https://pynetdicom.org/stable/reference/service_classes/storage.html
- **pydicom docs:** https://pydicom.github.io/pydicom/stable/guides/reading_writing.html
- **FastAPI JWT / PyJWT migration:** https://fastapi.tiangolo.com/tutorial/security/oauth2-jwt/
- **FastAPI PR #11589 (python-jose → PyJWT):** https://github.com/fastapi/fastapi/pull/11589
- **Next.js 15 App Router:** https://nextjs.org/docs/app
- **SWR:** https://swr.vercel.app/docs/revalidation
- **shadcn/ui:** https://ui.shadcn.com/docs/installation/next
- **In-memory JWT pattern:** https://marmelab.com/blog/2020/07/02/manage-your-jwt-react-admin-authentication-in-memory.html
