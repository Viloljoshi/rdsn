---
date: 2026-03-31
topic: client-demo
---

# Client Demo — End-to-End DICOM Anonymisation Pipeline

## Problem Frame

Phase 1 infrastructure is live. The platform has no working pipeline yet (Phases 2–9 are unbuilt). A client demo is needed within 3–4 weeks for two audiences simultaneously:

- **Hospital / PACS team** (technical buyer): wants to see a real DICOM file sent via C-STORE, anonymised with PHI stripped, then restored with PHI re-injected — the end-to-end clinical workflow.
- **Non-technical executive** (business buyer): wants to see a polished dashboard showing study status progression, compliance story, and audit trail — not raw DICOM.

The demo must run on the existing Docker Compose stack and use real DICOM files provided by the user.

---

## Requirements

**Phase 2 — Auth (Demo-scoped)**
- R1. JWT auth with two hardcoded demo users: `admin` (all access) and `readonly` (studies read-only). No LDAP/SSO required for demo.
- R2. Gateway enforces JWT validation on all non-health routes. Unauthenticated requests return 401.
- R3. Login endpoint (`POST /auth/token`) issues a JWT with `org_id`, `role`, and expiry claims.

**Phase 3 — DICOM SCP Ingest (Demo-scoped)**
- R4. DICOM SCP listens on port 11112 and accepts C-STORE requests from any AE Title (no allowlist enforcement for demo).
- R5. On C-STORE success: raw DICOM written to MinIO `originals/{org_id}/{study_id}/{filename}` immediately.
- R6. SCP enqueues an `anon_job` to the Valkey queue with `{org_id, study_id, s3_key, received_at}`.
- R7. A PACS simulator (Orthanc or dcm4che `storescu`) is documented in the demo runbook so the PACS team can see a real C-STORE send.

**Phase 4 — Anonymisation Engine (Demo-scoped)**
- R8. Engine BRPOPs `anon_job` from Valkey, reads DICOM from MinIO `originals/`.
- R9. Engine strips a minimum of 35 PHI DICOM tags per DICOM PS3.15 E.1 Safe Harbor attribute list. Pixel PHI OCR masking is out of scope for demo.
- R10. Engine generates a stable `alias_id` (UUID v4) per study and embeds it as a private DICOM tag in the anonymised file.
- R11. Engine writes anonymised DICOM to MinIO `anonymised/{org_id}/{alias_id}/{filename}`.
- R12. Engine writes `{org_id, study_id, alias_id, sha256_original, sha256_anonymised}` to the Secure Ledger.
- R13. Engine appends an anonymisation event to the Audit Log.
- R14. Study status is updated to `anonymised` in the ledger DB after successful write.

**Phase 5 — Secure Ledger (Demo-scoped)**
- R15. Ledger stores PHI ↔ alias_id mapping encrypted with AES-256-GCM per org_id.
- R16. Exposes internal REST endpoints: `POST /internal/ledger/store` and `GET /internal/ledger/{org_id}/{alias_id}`.
- R17. Key rotation is out of scope for demo — one hardcoded demo key per org_id is acceptable.

**Phase 6 — REST API Endpoints (Demo-scoped)**
- R18. `GET /studies` — returns paginated list of studies for the authenticated org with status field.
- R19. `GET /studies/{alias_id}` — returns study detail: status, timestamps, sha256 checksums. No PHI exposed.
- R20. `GET /studies/{alias_id}/anonymised` — returns the anonymised DICOM file as an octet-stream.
- R21. `POST /studies/{alias_id}/restore` — accepts multipart upload of processed DICOM, stores to MinIO `processed/`, enqueues `restore_job`.

**Phase 7 — Restore Engine (Demo-scoped)**
- R22. Engine BRPOPs `restore_job` from Valkey, reads processed DICOM from MinIO `processed/`.
- R23. Engine calls Secure Ledger `lookup` to decrypt original PHI by alias_id.
- R24. Engine re-injects the original PHI DICOM tags into the processed file.
- R25. Restored DICOM is written to MinIO `processed/{org_id}/{alias_id}/restored_{filename}` and made available via `GET /studies/{alias_id}/restored`.
- R26. Study status is updated to `restored`. Engine appends a restore event to Audit Log.
- R27. SHA-256 integrity check of the restored file against original checksum is performed and logged. Demo can log a warning rather than failing hard on mismatch.

**Phase 8 — Audit Log (Demo-scoped)**
- R28. Audit Log is append-only. Records contain: `{event_type, org_id, study_id, alias_id, actor, ts, outcome}`.
- R29. Audit records are queryable via internal REST API by org_id. Tamper-evident hash chaining is out of scope for demo.
- R30. Audit log is visible in the Admin Dashboard audit viewer.

**Phase 9 — Admin Dashboard (Demo-scoped)**
- R31. Next.js + TypeScript SPA, served on port 3001, calls the REST API.
- R32. Login screen: accepts admin or readonly credentials, stores JWT in memory (not localStorage).
- R33. Studies list view: shows all studies for org_id with status column (`Received → Anonymised → Delivered → Processed → Restored`) and timestamps.
- R34. Study detail view: shows status pipeline, alias_id, SHA-256 checksums, and a download button for the anonymised DICOM.
- R35. Audit log viewer: paginated table of audit events for the selected study or all studies.
- R36. Dashboard header includes compliance badge strip: HIPAA · GDPR · DPDP 2023 · IT Act 2000.
- R37. Admin role sees all studies + audit log + a simple study count/storage usage panel. Readonly role sees studies list only.

**Demo Runbook**
- R38. A `docs/demo/DEMO_RUNBOOK.md` documents the exact steps to run the demo: start stack, configure Orthanc/storescu, send DICOM, open dashboard, show anonymised output, upload processed file, show restored output.
- R39. Demo DICOM files (de-identified sample set) are committed to `docs/demo/sample-dicoms/` or documented as a download step if too large.

---

## Success Criteria

- A DICOM file sent via `storescu` (C-STORE) from a PACS simulator appears in the Admin Dashboard as `Received`, transitions to `Anonymised`, and the anonymised file is downloadable with all PHI tags stripped.
- Uploading the anonymised DICOM back via `POST /studies/{alias_id}/restore` produces a restored file with original PHI tags re-injected and verifiable with a DICOM viewer.
- The executive can log in to the dashboard, see the study pipeline status, scroll the audit log, and see compliance badges — without any technical narration needed.
- The demo runs fully on the existing Docker Compose stack with a single `make up`.

---

## Scope Boundaries

- **No pixel PHI masking** (R23 in main requirements) — tag-level anonymisation only for demo.
- **No LDAP/SSO** — two hardcoded demo users only.
- **No Kubernetes / Helm** — Docker Compose only.
- **No per-org key rotation** — one AES-256-GCM demo key per org is sufficient.
- **No DICOM SCU outbound push** — restore delivery is via REST download, not C-STORE back to PACS.
- **No audit hash chaining** — append-only log without tamper evidence for demo.
- **No webhook delivery** — alias_id is surfaced via dashboard and REST API only.
- **No billing/Grafana dashboard** — Grafana is running but no custom dashboards are needed for demo.

---

## Key Decisions

- **C-STORE ingest (not REST upload)**: The PACS team specifically needs to see DICOM protocol in use. Orthanc or dcm4che `storescu` handles this with zero custom code on the client side.
- **Demo-scoped auth**: Two hardcoded users remove Auth Service complexity (LDAP, token refresh, rate limiting) without undermining the RBAC story for the executive audience.
- **Status as a field on the ledger DB study record**: Simplest way to drive the dashboard pipeline view without a separate state machine service.
- **Next.js on port 3001**: Keeps it separate from the Gateway on 8000, matching the real architecture (Phase 9 plan). No nginx reverse proxy needed for demo.
- **Pixel PHI deferred**: Demonstrating PHI removal via tag stripping is the core value prop. Burnt-in pixel PHI is an edge case that would add weeks and distract from the demo narrative.

---

## Dependencies / Assumptions

- User's DICOM files contain real PHI and cannot be committed or shared. The demo will use a **public de-identified test set** — dcm4che sample files or TCIA are both suitable and freely available.
- Orthanc (open-source PACS simulator, Docker image: `jodogne/orthanc`) or dcm4che `storescu` CLI is used to send C-STORE — no additional license required.
- The existing Valkey (Redis-compatible) service is used as the job queue — no change needed.
- The dashboard calls the Gateway REST API directly — no BFF layer.

---

## Outstanding Questions

### Resolve Before Planning

*(None — all product decisions resolved.)*

### Deferred to Planning

- [Affects R7][Technical] Confirm whether Orthanc Docker sidecar or standalone `storescu` CLI is the better PACS simulator choice — Orthanc gives a richer UI story but adds a container; `storescu` is a single CLI command.
- [Affects R31][Technical] Confirm Next.js version and whether Tailwind CSS or a component library (shadcn/ui) is preferred for the dashboard.
- [Affects R14, R26][Technical] Confirm whether study status lives as a column on the ledger DB `studies` table or as a separate Redis key for simplicity during demo scope.

---

## Next Steps

Resolve the one blocking question above (PHI in sample files), then:

→ `/ce:plan` for **Demo Phase 2** — Auth Service + JWT middleware (unblocks everything else)
