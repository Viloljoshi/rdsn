# Radiant Shield — Project Overview & Architecture

> DICOM anonymisation & enterprise AI-routing platform. Receives medical imaging
> studies via DICOM C-STORE, strips PHI, stores files in object storage, routes
> anonymised studies to external AI vendors under policy control, and re-identifies
> the results before returning them to the hospital.
>
> _Living document — last refreshed 2026-06-03. Source of truth for "what exists today."_

---

## 1. What This Platform Does

Radiant Shield sits between a hospital's PACS and one or more **external AI vendors**.
It solves the core compliance problem of cloud medical-AI: you cannot send Protected
Health Information (PHI) to a third-party AI, but the AI's results must come back
attached to the *real* patient.

The platform does this in five movements:

1. **Ingest** — receive a study over the DICOM network protocol (C-STORE).
2. **Anonymise** — strip/replace PHI tags, regenerate UIDs, and vault the original
   PHI encrypted under an org-specific key.
3. **Route** — evaluate declarative routing rules (by Modality, Body Part, etc.) to
   pick an AI vendor destination and an anonymisation profile.
4. **Forward** — push anonymised pixels to the vendor (DICOMweb STOW-RS or DICOM
   C-STORE), optionally behind a PHI **assurance gate** that blocks leaks.
5. **Re-identify & return** — receive the AI's result (e.g. a Structured Report),
   re-inject the original PHI from the vault, and deliver it back to the hospital PACS.

Every state change is recorded in an **append-only audit log**, and the entire
lifecycle is observable in a **Next.js dashboard**.

### Design invariants (non-negotiable)
- `study_instance_uid` is **never** returned in any client-facing API — only the
  `alias_id` (UUID) is exposed.
- PHI lives only in the **Secure Ledger**, encrypted with AES-256-GCM under a
  per-org key. No other service stores plaintext PHI at rest.
- The audit log accepts `study_instance_uid` for routing but **never persists** it.
- Query strings are never logged (they may contain PHI).

---

## 2. System Architecture

### 2.1 Service Map (Docker Compose stack)

| Service | Tech | Port(s) | Role |
|---|---|---|---|
| **gateway** | FastAPI | 8000 (external) | The only external HTTP API. Study CRUD, downloads, routing/destination/profile config, review workflow, result webhook ingestion. |
| **auth** | FastAPI | 8001 (internal) | Issues JWTs (HS256) for demo users (`admin`, `readonly`). In-memory users, no DB. |
| **dicom-scp** | pynetdicom | 11112 + deliver thread | DICOM C-STORE listener (ingest). Also receives AI result SOPs and runs the deliver worker. |
| **anon-engine** | worker | metrics 8002 | Consumes `anon_jobs`. Anonymises, hashes, vaults PHI, evaluates routing rules, branches to review or forward. |
| **forward-engine** | worker | metrics 8006 | Consumes `forward_jobs`. Assurance gate + sends anonymised study to AI vendor (STOW-RS / C-STORE). |
| **result-engine** | worker | metrics 8007 | Dual-loop: re-identifies AI results (`reidentify_jobs`) and delivers them to hospital PACS (`result_ingest_jobs`). |
| **restore-engine** | worker | metrics 8003 | Consumes `restore_jobs`. Re-injects PHI into a processed ZIP (the manual restore path). |
| **secure-ledger** | FastAPI | 8004 (internal) | Encrypted PHI ↔ alias store. AES-256-GCM, org-scoped keys. |
| **audit-log** | FastAPI | 8005 (internal) | Append-only event store + incident query API. |
| **dashboard** | Next.js 15 | 3001 | Operator & admin SPA. |
| **pacs-simulator** | Flask/Gunicorn | 3002 (opt-in) | Hospital-side demo client: upload studies, watch the pipeline, receive results via inbound SCP. |
| **ai-vendor-simulator** | pynetdicom + Flask | 3003 + SCP 11115 | Demo AI vendor: accepts anonymised DICOM, returns a mock Structured Report. |
| **edge_agent** | Python daemon + CLI (client-installed) | outbound-only by default; optional inbound C-STORE SCP (11115) when `SCP_ENABLED` | Runs inside the **client's** secure network: bulk folder ingest **or** PACS push ingest (the hospital PACS auto-forwards studies to the edge's C-STORE SCP), **local** anonymise + PHI vault, forwards only de-identified studies to central, polls for AI results, re-identifies locally, delivers to local PACS. Installed via `scripts/install-edge.sh`. See `docs/edge/README.md`. |

Supporting infra: **MinIO** (S3, buckets `originals/` `anonymised/` `processed/`/`results/`),
**Valkey 8** (job queues + pub/sub), **PostgreSQL 17 ×2** (`alias_ledger`, `audit_log`),
**Prometheus + Grafana**.

### 2.2 Network Topology (4 Docker networks)

- `frontend` (bridge): gateway, dicom-scp, dashboard, pacs-simulator — internet-reachable.
- `backend` (bridge, **internal: true**): gateway, auth, anon/forward/result/restore engines,
  secure-ledger, audit-log, both DBs, valkey — **no outbound internet**.
- `storage` (bridge): gateway, dicom-scp, anon/forward/result/restore engines, minio.
- `monitoring` (bridge): all services — Prometheus scrapes `/metrics`.

This isolation is a compliance feature: services that touch PHI cannot reach the internet.

---

## 3. The Study Pipeline (end to end)

```
Hospital / PACS Simulator
   │  DICOM C-STORE (or POST /api/send)
   ▼
[dicom-scp :11112]  ──writes originals/{org}/{study_uid}/{sop}.dcm to MinIO
   │                  upserts studies row (status: receiving)
   │  on EVT_RELEASED → status: received, enqueue anon_jobs
   ▼ Valkey: anon_jobs
[anon-engine]  BLMOVE anon_jobs → anon_jobs_processing (atomic, crash-safe)
   │  anonymise → anonymised/{org}/{alias}/{anon_sop}.dcm
   │  vault PHI in Secure Ledger (encrypted)
   │  evaluate routing rules → matched_rule_id, matched_destination_id
   │  PHI-risk modalities (US/SC/NM) → pending_review
   │
   ├──(no AI rule)──► status: anonymised → [deliver worker] C-STORE → delivered
   │
   └──(AI rule / approved)──► status: forwarding → Valkey: forward_jobs
                                 ▼
                          [forward-engine]
                             │  download anonymised files
                             │  ASSURANCE GATE (if rule.assurance_enabled):
                             │     re-scan for PHI; on hit → status: blocked + webhook alert
                             │  send via DICOMweb STOW-RS or C-STORE → AI vendor
                             │  status: forwarded
                                 ▼
                          [ai-vendor-simulator] processes, returns SR via C-STORE
                                 ▼
                          [dicom-scp] detects result SOP (SR/GSPS/SEG)
                             │  store to results/ MinIO
                             │  enqueue reidentify_jobs + result_ingest_jobs
                                 ▼
                          [result-engine]
                             │  re-identify: inject PHI from Secure Ledger
                             │  write processed/{org}/{alias}/...  status: ai_completed
                             │  if rule.result_return_enabled → C-STORE result to
                             │     hospital PACS (source AE or override)  → ai_result_delivered
                                 ▼
                          Hospital PACS Simulator (inbound SCP :11113) displays result

   — Manual restore path —
[gateway POST /studies/{alias}/restore]  accepts ZIP → Valkey: restore_jobs
   ▼
[restore-engine]  re-inject PHI → processed/{org}/{alias}/restore.zip  status: restored
```

### 3.1 Study Status State Machine

Canonical enum in `packages/shared/shared/study_status.py`:

```
Standard path:
  receiving → received → anonymising → anonymised → delivered → restoring → restored

AI-routing branch:
  anonymised → pending_review → forwarding → forwarded
            → results_received → reidentifying → ai_completed
            → ai_result_available | ai_result_delivered | ai_result_failed

Failure / hold states:
  blocked (assurance gate or review reject), forwarding_failed
```

### 3.2 Job Queues (Valkey)

Every queue has a paired `*_processing` queue; workers use `BLMOVE` for atomic,
crash-safe pickup, with startup orphan-recovery re-queuing anything stuck.

| Queue | Producer → Consumer |
|---|---|
| `anon_jobs` | dicom-scp → anon-engine |
| `forward_jobs` | anon-engine (or gateway on review-approve) → forward-engine |
| `deliver_jobs` | anon-engine / gateway → dicom-scp deliver worker |
| `reidentify_jobs` | dicom-scp / gateway → result-engine (main loop) |
| `result_ingest_jobs` | dicom-scp → result-engine (daemon loop) |
| `restore_jobs` | gateway → restore-engine |
| `study_status_changed` | all services (webhook fan-out) |

---

## 4. Data Model

### 4.1 `alias_ledger` database
- **`studies`** — single source of truth for pipeline state: `org_id`,
  `study_instance_uid`, `alias_id`, `alias_study_uid`, `status`, `files_received`,
  `source_ae_title/host/port`, `sha256_original/anonymised/restored`,
  `matched_rule_id`, `matched_destination_id`, timestamps.
- **`alias_mappings`** — `alias_id`, `org_id`, `encrypted_phi`, `nonce` (Secure Ledger only).
- **`routing_rules`** — priority-ordered policy: conditions (DICOM-tag AND-logic),
  `destination_id`, `profile_id`, `assurance_enabled` + `assurance_alert_webhook`,
  `result_return_enabled` + `result_return_ae_override`, `enabled`.
- **`ai_destinations`** — vendor endpoints: `protocol` (dicomweb | cstore),
  `endpoint_url` / `ae_title` / `host` / `port`, `encrypted_credentials` + nonce,
  `retry_max`, `retry_backoff_seconds`, `result_timeout_hours`, `tls_required`, `enabled`.
- **`anonymisation_profiles`** — preset (locked) + custom tag-action overrides.
- **`platform_settings`** — webhook URL, auto-send config.

### 4.2 `audit_log` database
- **`audit_events`** — append-only: `event_type`, `org_id`, `alias_id`, `actor`,
  `outcome`, `metadata` (JSONB), `created_at`. No UPDATE/DELETE. `study_instance_uid`
  is accepted for routing but never written.

### 4.3 Migrations
No Alembic. Init scripts in `infra/postgres/*/init/` run once on first volume creation;
`infra/postgres/ledger/migrations/` (001–007) are applied manually to existing volumes.
`make destroy && make up` always produces an up-to-date schema.

Migration history (= feature timeline at the schema level):
1. `001_study_level_processing` — core study/alias tables
2. `002_platform_settings`
3. `003_source_pacs_columns`
4. `004_ai_routing_tables` — routing_rules, ai_destinations, profiles
5. `005_assurance_gate`
6. `006_result_delivery`
7. `007_remove_rest_protocol`

---

## 5. Gateway API Surface (external)

**Public (no JWT):** `POST /auth/token` (proxy), `POST /results/{alias_id}`
(AI result webhook, per-destination HMAC-SHA256 or Bearer auth), `GET /health`.

**Protected (JWT):**
- **Studies** — `GET /studies`, `GET /studies/{alias}`, `GET .../anonymised` (stream ZIP),
  `GET .../restored` (stream ZIP), `POST .../deliver`, `POST .../restore`,
  `PATCH .../unblock` (admin).
- **Review** — `GET /review`, `POST /review/{alias}/approve` (admin),
  `POST /review/{alias}/reject` (admin).
- **Destinations** — full CRUD + `POST /destinations/{id}/test` (admin writes;
  credentials AES-encrypted, redacted for non-admin; SSRF-validated URLs).
- **Routing rules** — full CRUD + `PATCH /routing-rules/{id}/priority` (admin).
- **Profiles** — `GET`, `POST /profiles/clone/{id}`, `PATCH`, `DELETE` (admin).
- **Audit** — `GET /audit-events`, `GET /audit-events/incidents` (proxy to audit-log).
- **Config** — `GET/PATCH /webhook-url`, `GET/PATCH /auto-send`.
- **Admin** — `POST /demo-reset` (only when `DEMO_MODE=true`).

Error envelope everywhere: `{"error": {"code": "snake_case", "message": "..."}}`.

---

## 6. Dashboard (operator & admin UI)

Next.js 15 App Router, React 19, TypeScript, Tailwind 4, SWR. JWT stored client-side;
`(protected)` route group guards on auth readiness; 401 → logout.

| Section | Page | What it offers |
|---|---|---|
| Operations | **Studies** | Live list (5s refresh), KPIs, search by alias/status. |
| | **Study detail** | Pipeline progress viz, SHA-256 integrity hashes, AI routing info (rule + destination), assurance status, AI result status, download/restore/unblock actions. |
| | **Review queue** | Cards for `pending_review` studies with Approve/Reject. |
| | **Audit trail** | Searchable, paginated immutable event log; filter by incident type & date. |
| AI Routing | **Destinations** | CRUD for AI vendor endpoints (DICOMweb / C-STORE), auth type, status. |
| | **Routing rules** | Priority-ordered rule table with reorder, condition builder, assurance & result-return toggles. |
| | **Profiles** | Preset (locked) + custom anonymisation profiles; clone/edit/delete, per-tag action editor. |
| Admin | **Settings** | Webhook URL; auto-send modes (off / source PACS / custom PACS); system info. |

Compliance badges (HIPAA, GDPR, DPDP 2023, IT Act) appear in the sidebar/login.

---

## 7. Shared Library (`packages/shared/shared/`)

| Module | Purpose |
|---|---|
| `settings.py` | `BaseAppSettings` (pydantic-settings) base for all services. |
| `logging.py` | structlog JSON config. |
| `health.py` | `/health` router factory. |
| `metrics.py` | Prometheus instrumentator factory. |
| `middleware.py` | `RequestContextMiddleware` — X-Request-ID, structlog binding (path only, never query). |
| `crypto.py` | AES-256-GCM encrypt/decrypt for PHI at rest. |
| `validation.py` | PS3.15 3-tier PHI-presence checker (powers the assurance gate). |
| `study_status.py` | Canonical pipeline status enum. |
| `queue_names.py` | Redis/Valkey queue-name constants (single source of truth). |
| `event_publisher.py` | Fire-and-forget webhook status publisher. |

---

## 8. Feature Status — What's Built vs. In Flight

### ✅ Done (shipped & tested)
- **Core infra foundation** — Docker Compose stack, 4 networks, MinIO/Valkey/2×Postgres/Prometheus/Grafana.
- **Ingest & anonymisation pipeline** — C-STORE receive, study-level batch processing,
  PHI stripping, UID regeneration, encrypted PHI vault, manifest hashing.
- **Study-level processing & retrieval** — multi-file per study, ZIP download, C-STORE push-back.
- **Manual restore path** — upload processed ZIP, re-inject PHI, restored download.
- **Audit log** — append-only events + incident query API, full lifecycle coverage.
- **PACS Simulator** — folder/ZIP drag-drop upload, atomic batch queuing, live worklist
  with webhook/SSE status, anonymised + AI-SR tag viewers, demo reset, inbound result SCP.
- **Enterprise AI routing platform** — routing rules (declarative tag match, priority,
  Modality multi-select OR-logic), AI vendor destinations, anonymisation profiles.
- **Routing assurance gate** — per-rule PHI re-validation before vendor forwarding,
  block + webhook alert on leak (plus hardening pass).
- **Destination config & AI result delivery** — STOW-RS/C-STORE egress, result
  re-identification, return-to-PACS (source or override AE).
- **Demo AI vendor simulator** — inbound SCP, mock SR generation, status UI.
- **Protocol cleanup** — REST egress removed; only DICOMweb STOW-RS + C-STORE supported.
- **Pipeline assurance labels** — dashboard pipeline/step coverage for `ai_result_*` states.

### 🔭 Roadmap / known gaps
- **Multi-tenant auth** — currently a single `demo-org` with hardcoded users; real
  org/user management and SSO are not yet built.
- **Migrations tooling** — Alembic deferred; migrations are manual SQL scripts today.
- **Internal service auth** — Secure Ledger relies on network isolation; an
  `X-Internal-Secret` header was scoped but verify against current code before relying on it.
- **Production hardening** — single uvicorn worker per service (logging is configured at
  module level); horizontal scaling needs the documented refactor.

> _The authoritative, dated record of intent lives in `docs/brainstorms/` (requirements)
> and `docs/plans/` (implementation plans), named `YYYY-MM-DD-NNN-<type>-<slug>`.
> 31 brainstorms / 26 plans as of this writing — see §10._

---

## 9. Developer Quickstart

```bash
make up                    # build + start the full stack
make down                  # stop (keep volumes)
make destroy               # stop + wipe volumes (DATA LOSS; FORCE=1 to skip prompt)
make demo-reset            # clean slate for a demo (FORCE=1 destroy + up)
make logs [service=gateway]
make test                  # all pytest sessions
make lint                  # ruff + mypy

# Opt-in demo client (not started by make up):
docker compose --profile pacs_simulator up pacs-simulator

# Dashboard (excluded from uv workspace):
cd services/dashboard && npm install && npm test
```

**Key gotchas** (full list in `CLAUDE.md`): Valkey password must be alphanumeric;
DB URL is `postgresql://` not `postgresql+asyncpg://`; `NEXT_PUBLIC_API_URL` is baked at
build time; Alpine images are rejected (use `python:3.12-slim-bookworm`); Prometheus
instrumentation must happen in `create_app()`, not the lifespan.

---

## 10. Where to Read More

- **`CLAUDE.md`** — repo conventions, code patterns, PHI safety rules, gotchas.
- **`docs/brainstorms/`** — dated requirements explorations (the "why").
- **`docs/plans/`** — dated implementation plans (the "how"), e.g.
  `2026-04-11-001-feat-enterprise-ai-routing-platform-plan.md` is the AI-routing keystone.
- **`docs/solutions/`** — post-mortem learnings (build-errors / integration-issues / test-failures).
- **`docs/demo/DEMO_RUNBOOK.md`** — end-to-end demo walkthrough.
- **`infra/postgres/ledger/init/01_schema.sql`** + `migrations/` — the schema of record.
```
