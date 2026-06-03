---
date: 2026-04-13
topic: dicom-assurance-scp
---

# DICOM Anonymisation Assurance Service

## Problem Frame

Healthcare organisations increasingly use third-party AI analysis vendors whose platforms include a built-in PACS with anonymisation. The vendor's claim — "we anonymise before the AI sees the data" — cannot be independently verified by the client. Clients using systems such as Intelerad IntelePACS need a trust boundary they control: an independent service that confirms PHI has actually been removed before studies reach the vendor's AI model.

The assurance service sits **inline** in the DICOM routing path. The vendor configures their anonymised output to target the assurance service's AE title. The assurance service validates each study and either forwards clean studies to the real AI endpoint or blocks and alerts on violations. Neither the vendor PACS nor the AI model requires any other change.

## Data Flow

```
Hospital PACS (Intelerad or equivalent)
      │  PHI studies
      ▼
Vendor PACS  — "we anonymise here"
      │  anonymised output → points to assurance AE title
      ▼
┌─────────────────────────────────────┐
│  ASSURANCE SCP  (this service)      │
│  DICOM C-STORE receiver             │
│  PS3.15 + empty-value validation    │
│  PASS → C-STORE forward to AI       │
│  FAIL → block + log + alert         │
└─────────────────────────────────────┘
      │  clean studies only
      ▼
Vendor AI Model
```

## Requirements

**DICOM Reception**
- R1. The service MUST expose a DICOM SCP that accepts C-STORE associations on a configurable AE title, IP, and port.
- R2. The SCP MUST accept all standard DICOM SOP classes that an AI analysis vendor would send (CT, MR, CR, DX, PT, US, SC at minimum).
- R3. Association acceptance MUST be restricted to a configurable list of calling AE titles (the vendor PACS) to prevent unauthorised study injection.

**Validation**
- R4. Each received SOP instance MUST be validated against all 39 DICOM PS3.15 Basic Confidentiality Profile tags before any forwarding decision is made.
- R5. Validation MUST distinguish three states per tag: **absent** (clean), **present but empty/zero-length** (compliant), and **present with non-empty value** (violation). Only the third state constitutes a violation.
- R6. Known dummy/replacement values (`ANONYMOUS`, `UNKNOWN`, `^^^^^`, `19000101` for dates, zero-length UIDs) MUST be treated as compliant, not as violations.
- R7. Validation MUST complete with `stop_before_pixels=True` — pixel data MUST NOT be loaded.
- R8. Private tags MUST be flagged as a **warning** (not a hard violation) when present, with the tag group/element recorded. The assurance statement must note that private tag content cannot be semantically verified.

**Forwarding**
- R9. If all SOP instances in a study pass validation, the service MUST forward the complete study to a configured downstream DICOM destination (AE title, IP, port) via C-STORE.
- R10. Forwarding MUST occur only after the full study is received (EVT_RELEASED or configurable per-instance mode).
- R11. If any SOP instance in a study fails validation, the entire study MUST be blocked — no instances from that study are forwarded.
- R12. Blocked studies MUST be retained locally (configurable retention period) so they can be reviewed or re-submitted after the vendor fixes the anonymisation.

**Audit Log**
- R13. Every validated study MUST produce an audit record containing: timestamp, Study Instance UID (for internal reference only), calling AE title, study result (pass/block), list of violated tags per failing SOP instance, and whether private tags were present.
- R14. The audit log MUST be queryable via a REST API with filters for date range, result (pass/block), and calling AE title.
- R15. Audit records MUST be append-only and tamper-evident (no update or delete operations).

**Alerting**
- R16. On a block event, the service MUST fire a configurable alert. Supported alert channels for MVP: HTTP webhook (POST with JSON payload) and structured log entry at ERROR level.
- R17. The alert payload MUST include: timestamp, calling AE title, number of violations, violated tag names, and a human-readable summary.

**Configuration and Operations**
- R18. All configuration (downstream AE, allowed calling AEs, alert webhook URL) MUST be provided via environment variables. Blocked-study retention period MUST be configurable via the dashboard UI and persisted in the audit store.
- R19. The service MUST expose a `/health` endpoint and Prometheus metrics (studies received, passed, blocked, validation latency).
- R20. The service MUST be deployable as a standalone Docker container with no mandatory dependency on the rest of this platform's infrastructure (no shared DB, no Valkey, no MinIO required).

**Dashboard Integration (optional for MVP)**
- R21. The gateway MAY expose a `/assurance/studies` endpoint that proxies the assurance service's audit log for display in the dashboard.

## Scope Boundaries

- Pixel-burned PHI (burned-in annotation text in image data) is **out of scope** — detecting this requires OCR/computer vision and is a separate capability.
- HL7 / FHIR integration is out of scope — this is DICOM-only.
- The service does not anonymise studies itself — it only validates. Remediation is the vendor's responsibility.
- DICOMweb (STOW-RS, WADO-RS) is out of scope for MVP — standard DIMSE C-STORE only.
- Multi-tenancy (multiple vendor AEs mapped to different AI endpoints) is out of scope for MVP — single configured downstream AI endpoint only.

## Success Criteria

- A study with a non-empty `PatientName` tag sent via C-STORE is blocked and never forwarded to the AI endpoint.
- A study with `PatientName = ""` or `PatientName` absent passes and is forwarded.
- A study with private tags present passes (no hard block) but the audit record notes the private tags.
- Audit records for the last 30 days are queryable and exportable as JSON.
- The service can be handed to a client's IT team with a one-page integration guide: configure your vendor PACS AE routing destination to point here.

## Key Decisions

- **Inline blocking over audit-only**: Client needs enforcement power, not just visibility.
- **DICOM SCP not HTTP upload**: Vendor PACS speaks DICOM; requiring HTTP would mean client-side scripting, which adds fragility and IT friction.
- **Standalone service not an extension of the existing dicom_scp**: The existing SCP is tightly coupled to the full platform pipeline (MinIO, Valkey, full DB). The assurance service must be deployable independently at a client site.
- **Empty/zero-length = compliant**: PS3.15 allows Z-actions (zero-length replacement). Flagging empty values as violations would produce false positives against legitimately anonymised studies.
- **Private tags = warning not hard block**: Hard-blocking on private tags would reject studies from vendors who use private blocks for non-PHI metadata (e.g., acquisition parameters). The audit record still captures presence.

## Dependencies / Assumptions

- The vendor PACS can be configured to route anonymised output to an arbitrary DICOM AE title — standard feature of all enterprise PACS including Intelerad IntelePACS, Sectra PACS, Fujifilm Synapse, and GE Centricity.
- The client's network allows outbound DICOM C-STORE from the assurance service to the vendor AI endpoint (typically port 104 or 11112).
- `pynetdicom` and `pydicom` are already used in this codebase — no new DICOM library dependency.

## Outstanding Questions

### Resolve Before Planning
_(none — all blocking questions resolved)_

### Deferred to Planning
- [Affects R9][Technical] Should forwarding use a persistent connection or per-study association? Needs research on pynetdicom association pooling.
- [Affects R5][Needs research] Enumerate all VR-specific empty-value patterns per DICOM PS3.5 (DA, TM, PN, LO, SH, UI, CS) to ensure R5/R6 are fully specified in code.
- [Affects R20][Technical] Determine whether the assurance audit log should use SQLite (fully self-contained) or optionally use the shared PostgreSQL (for orgs that already run this platform). SQLite is the safer default for standalone deployments.

## Next Steps

→ `/ce:plan`
