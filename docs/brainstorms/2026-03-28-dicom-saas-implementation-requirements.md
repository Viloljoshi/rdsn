---
date: 2026-03-28
topic: dicom-saas-implementation
---

# DICOM PHI/PII Anonymisation & Restoration Platform — Implementation Requirements

## Problem Frame

A hospital PACS system sends DICOM images containing PHI/PII to our platform. We anonymise the images, deliver them to a third party (AI vendor, tele-rad, research), receive processed results back, and restore the original PHI before returning to the PACS. The platform must be multi-tenant, compliance-ready (HIPAA, GDPR, DPDP 2023, IT Act 2000), and auditable end-to-end.

The architecture is fully defined. This document captures the phased build plan so that implementation can proceed service by service without reinventing decisions.

---

## Architectural Decisions (Frozen — from existing architecture plan)

| Decision | Detail |
|---|---|
| Backend | Python / FastAPI for all services |
| Frontend | Next.js + TypeScript (Admin Dashboard) |
| DICOM library | pynetdicom (SCP/SCU) + pydicom (tag manipulation) |
| Object storage | MinIO — three buckets: `originals/`, `anonymised/`, `processed/` |
| Queue | Redis (BRPOP pattern) |
| Database | PostgreSQL × 2 (Alias Ledger DB + Audit DB) |
| Encryption | AES-256-GCM for PHI at rest in Secure Ledger |
| Auth | JWT + RBAC + SSO/LDAP |
| Observability | Prometheus + Grafana (technical deployment only) |
| Repo structure | **Monorepo** — all services under `services/`, shared config at root |
| Deployment path | **Docker Compose** (dev + staging) → **Kubernetes** (production) |
| Compliance badges | HIPAA · GDPR · DPDP 2023 · IT Act 2000 |

---

## Requirements

**Phase 1 — Infrastructure Foundation**
- R1. Monorepo skeleton: root `docker-compose.yml`, `services/` directory, shared `pyproject.toml` or `requirements/` layout, `.env.example`.
- R2. Docker Compose stack runs: MinIO (3 buckets pre-created), Redis, PostgreSQL × 2 (ledger DB + audit DB), Prometheus, Grafana.
- R3. Skeleton FastAPI Gateway service: health endpoint, structured JSON logging, Prometheus metrics endpoint.
- R4. Makefile (or `just`) with targets: `up`, `down`, `logs`, `migrate`, `test`.
- R5. Each service has its own `Dockerfile` (multi-stage: builder + slim runtime).

**Phase 2 — Auth & Gateway Core**
- R6. Auth Service issues and validates JWT tokens with org_id and role claims.
- R7. Auth Service supports RBAC with at minimum: `admin`, `operator`, `readonly` roles.
- R8. FastAPI Gateway enforces JWT validation on all non-health routes.
- R9. Gateway performs org_id tenant routing — all downstream calls carry org_id context.
- R10. Gateway applies per-tenant rate limiting.
- R11. Auth Service has LDAP/SSO integration hooks (config-driven, not hardcoded).

**Phase 3 — DICOM Ingest (SCP)**
- R12. DICOM SCP listens on port 11112, accepts C-STORE requests from PACS.
- R13. SCP validates AE Title against a per-tenant allowlist before accepting transfer.
- R14. On successful C-STORE: raw DICOM is written to MinIO `originals/{org_id}/{study_id}/{filename}` immediately, before any processing.
- R15. SCP enqueues an `anon_job` message to Redis with `{org_id, study_id, s3_key, received_at}`.
- R16. SCP logs every C-STORE event (success and failure) to the Audit Log asynchronously.

**Phase 4 — Anonymisation Engine**
- R17. Engine is a stateless worker that BRPOPs `anon_job` messages from Redis.
- R18. Engine reads raw DICOM from MinIO `originals/` using the S3 key from the job.
- R19. Engine strips a minimum of 35 PHI DICOM tags per DICOM PS3.15 E.1 Safe Harbor attribute list.
- R20. Engine generates a stable `alias_id` (UUID v4) per study and embeds it in the anonymised file.
- R21. Engine writes the PHI-free DICOM to MinIO `anonymised/{org_id}/{alias_id}/{filename}`.
- R22. Engine writes a SHA-256 checksum of both the original and anonymised file to the job record.
- R23. Pixel PHI sub-module: detects burnt-in PHI via OCR/CV and applies pixel masking before write.
- R24. Engine sends `{org_id, study_id, alias_id, sha256_original, sha256_anonymised, ts}` to the Secure Ledger.
- R25. Engine logs the anonymisation event to the Audit Log (async).

**Phase 5 — Secure Ledger Service**
- R26. Ledger stores PHI ↔ alias_id mapping encrypted with AES-256-GCM.
- R27. Each org_id has its own encryption key — platform does not hold a master key that spans tenants.
- R28. Ledger exposes internal gRPC or REST endpoints: `store(org_id, alias_id, phi_payload)` and `lookup(org_id, alias_id) → phi_payload`.
- R29. Ledger persists to the Alias Ledger PostgreSQL database.
- R30. Key rotation is supported per org_id without requiring re-encryption of all records in a single transaction.

**Phase 6 — REST API Endpoints**
- R31. `GET /studies/{alias_id}/anonymised` — returns the anonymised DICOM file for the given alias, requires authenticated org_id match.
- R32. `POST /studies/{alias_id}/restore` — accepts multipart/form-data with the processed DICOM file, stores it to MinIO `processed/{org_id}/{alias_id}/{filename}`, enqueues a `restore_job`.
- R33. `GET /studies` — paginated list of studies for the org, with status (pending / anonymised / processing / restored).
- R34. `GET /studies/{alias_id}` — study detail with status, timestamps, and SHA-256 checksums.
- R35. All endpoints return structured JSON error responses with error codes.

**Phase 7 — Restore Engine**
- R36. Engine BRPOPs `restore_job` messages from Redis.
- R37. Engine reads the processed DICOM from MinIO `processed/` — never from `anonymised/`.
- R38. Engine calls Secure Ledger `lookup` to decrypt the original PHI by alias_id.
- R39. Engine re-injects PHI DICOM tags into the processed file.
- R40. Engine verifies SHA-256 integrity of the restored file against the original checksum stored in the Ledger.
- R41. Engine returns the restored DICOM via the Gateway → DICOM SCP → C-STORE back to PACS.
- R42. Engine logs the restoration event to the Audit Log (async).

**Phase 8 — Audit Log Service**
- R43. Audit Log is append-only; records must never be deleted or updated.
- R44. Each audit record contains: `{event_type, org_id, study_id, alias_id, actor, ts, outcome, sha256}`.
- R45. Audit Log is tamper-evident: each record includes a hash of the previous record (chain integrity).
- R46. Audit records are queryable via internal API by org_id, study_id, date range, and event_type.
- R47. Audit records persist to the Audit PostgreSQL database.

**Phase 9 — Admin Dashboard**
- R48. Next.js + TypeScript SPA served separately, calls the REST API.
- R49. Views: Studies list, Study detail, Audit log viewer, User/RBAC management, Billing/metrics.
- R50. All views are RBAC-gated: `admin` sees all; `operator` sees studies + audit; `readonly` sees studies.
- R51. Dashboard shows per-study status pipeline: Received → Anonymised → Delivered → Processed → Restored.
- R52. Billing view shows per-tenant study counts and storage usage pulled from Prometheus metrics.

**Phase 10 — Observability**
- R53. All services expose a `/metrics` endpoint in Prometheus exposition format.
- R54. Key metrics per service: request count, error rate, latency (p50/p95/p99), queue depth, processing time.
- R55. Per-tenant billing counters: `dicom_studies_anonymised_total{org_id}`, `dicom_studies_restored_total{org_id}`.
- R56. Grafana dashboards shipped as provisioned JSON: system health dashboard + per-tenant billing dashboard.
- R57. Alerts defined for: queue depth > threshold, error rate spike, Ledger lookup failure.

**Phase 11 — Kubernetes & Production Hardening**
- R58. Helm chart per service with configurable replicas, resource limits, and liveness/readiness probes.
- R59. Kubernetes Secrets used for all credentials (DB passwords, MinIO keys, JWT secret, Ledger org keys).
- R60. HPA configured on Anonymisation Engine and Restore Engine, scaling on Redis queue depth metric.
- R61. MinIO deployed with PVC-backed persistent volumes (or external S3-compatible endpoint config).
- R62. PostgreSQL deployed with WAL archiving enabled for point-in-time recovery.
- R63. NetworkPolicy restricts: `originals/` bucket accessible only by SCP and Anon Engine; `processed/` only by REST API and Restore Engine.

**Anonymisation Completion Notification**
- R67. When anonymisation completes, the platform POSTs a webhook to a per-org configured callback URL containing `{alias_id, study_uid, status: "anonymised", org_id, anonymised_at}`.
- R68. Webhook delivery is at-least-once with exponential backoff retry (max 5 attempts). Failed deliveries are logged to the Audit Log.
- R69. Webhook URL is configurable per org_id in the Admin Dashboard.

**DICOM SCU (Outbound Delivery)**
- R64. DICOM SCU (part of DICOM Adapter service) can optionally push anonymised DICOM via C-STORE to a configured third-party endpoint.
- R65. SCU endpoint is configured per org_id (AE Title, host, port) — not global.
- R66. SCU push is triggered by a flag on the study job; default is REST pull (R31).

---

## Success Criteria

- A PACS can C-STORE a DICOM file and receive back the PHI-restored version via C-STORE with zero PHI leakage in the intermediate anonymised file.
- An org_id cannot access another org's data at any layer (storage, queue, ledger, audit).
- The Audit Log provides a complete, tamper-evident trace of every event for a given study.
- The platform can process a study end-to-end (ingest → anonymise → restore) within 60 seconds under normal load.
- All compliance badges (HIPAA, GDPR, DPDP 2023, IT Act 2000) can be evidenced from the Audit Log and Secure Ledger design.

---

## Scope Boundaries

- We do not build a PACS or RIS system — we integrate with existing PACS via DICOM C-STORE.
- We do not manage the client's relationship with the third party — we provide anonymised DICOM and accept processed results back.
- Pixel PHI masking (R23) is in scope but pixel AI model training is out of scope — use an off-the-shelf OCR library (e.g., Tesseract or EasyOCR).
- Billing invoicing and payment processing are out of scope — the billing view (R52) is usage reporting only.
- DICOM SCU push (R64–R66) is optional and should not block Phase 3–7 delivery.

---

## Key Decisions

- **Monorepo**: Reduces cross-service friction during early build; single CI pipeline.
- **Docker Compose first**: Fastest path to a runnable local stack; K8s added in Phase 11 without rework.
- **Three MinIO buckets**: Strict separation enables bucket-level IAM policies that enforce data isolation without application-level guards alone.
- **Redis BRPOP pattern**: Stateless workers scale horizontally without coordinator; burst absorption without message loss.
- **Anonymisation completion notification via webhook**: Platform POSTs alias_id to a per-org callback URL on completion. This is how the PACS operator's automation receives the alias_id without polling. Operator can also look up alias_id via REST or Admin Dashboard.
- **Per-org_id Ledger key (Platform-managed KMS)**: Platform holds per-org AES-256-GCM keys in HashiCorp Vault (or equivalent). Each org gets its own key — a breach of one org's key does not expose other orgs. Keys are audited. Hospital clients have no key management burden. This is the industry-standard approach for healthcare SaaS (HIPAA-compliant).
- **Audit chain integrity**: Hash chaining makes log tampering detectable, which is required for HIPAA audit controls.
- **Next.js for Admin Dashboard**: SSR for auth-gated routes, strong TypeScript ecosystem, pairs cleanly with FastAPI JSON API.

---

## Dependencies / Assumptions

- `pynetdicom` is the DICOM SCP/SCU library; `pydicom` handles tag-level manipulation.
- MinIO SDK for Python (`minio`) is used for object storage operations.
- Pixel PHI detection uses Tesseract or EasyOCR — choice deferred to Phase 4 planning.
- LDAP/SSO integration uses an existing identity provider — the platform integrates, not implements.
- The Secure Ledger internal API is HTTP/REST (not gRPC) for Phase 5; gRPC can be evaluated in Phase 11.

---

## Outstanding Questions

### Resolve Before Planning

*(None — all product decisions resolved.)*

### Deferred to Planning

- [Affects R23][Needs research] Which OCR library (Tesseract vs EasyOCR vs cloud Vision API) is viable for burnt-in pixel PHI detection at DICOM image resolutions? Evaluate accuracy and offline-only requirement.
- [Affects R15, R36][Technical] Redis key prefix and TTL strategy for `anon_job` and `restore_job` queues — confirm dead-letter queue approach for failed jobs.
- [Affects R62][Technical] PostgreSQL replication topology for the two databases — verify whether a single Postgres instance with two databases or two separate instances is preferred.
- [Affects R28][Technical] Secure Ledger internal transport: confirm REST over localhost/network vs. gRPC for Phase 5.

---

## Build Phase Order (Senior Architect Recommendation)

| Phase | Deliverable | Unblocks |
|---|---|---|
| 1 | Monorepo + Docker Compose infra | Everything |
| 2 | Auth Service + Gateway | All API surfaces |
| 3 | DICOM SCP + MinIO ingest | Anon Engine |
| 4 | Anonymisation Engine + Pixel PHI | Ledger, REST API |
| 5 | Secure Ledger | Restore Engine |
| 6 | REST API endpoints | Admin Dashboard, Restore |
| 7 | Restore Engine + DICOM SCU return | End-to-end flow |
| 8 | Audit Log Service | Compliance evidence |
| 9 | Admin Dashboard (Next.js) | Operator visibility |
| 10 | Observability (Prometheus + Grafana) | Billing, alerting |
| 11 | Kubernetes + Helm + HPA | Production deployment |
| 12 | DICOM SCU outbound (optional) | Third-party push |

---

## Next Steps

→ `/ce:plan` for Phase 1 — Infrastructure Foundation (monorepo skeleton + Docker Compose stack).
