---
date: 2026-04-14
topic: destination-config-and-result-delivery
---

# AI Destination Configuration Completeness & Vendor Result Delivery

## Problem Frame

Two structural gaps exist in the current AI routing pipeline:

**Gap 1 — Destination form is incomplete.** The database schema for `ai_destinations` already stores every field needed for DICOM C-STORE connections (`ae_title`, `host`, `port`, `tls_required`) and for result handling (`return_method`, `expected_result_format`, `result_timeout_hours`, `webhook_secret`). The gateway API exposes all of them. But `DestinationForm.tsx` only collects `name`, `protocol`, `endpoint_url`, `auth_type`, and `is_active`. C-STORE destinations cannot actually connect; result configuration is invisible to admins.

**Gap 2 — No vendor result receiver.** When a vendor AI finishes processing a study, it C-STOREs result objects (DICOM SR, GSPS, SEG) back to the platform's SCP. The SCP has no logic to recognise these as AI results, link them to an `alias_id`, or trigger the re-identification + hospital delivery pipeline. The `result_engine` service handles re-identification of already-received results but nothing feeds it inbound vendor results today.

Research confirms: **C-STORE back to our SCP is the industry-standard result delivery mechanism** used by Intelerad (via InteleOrchestrator), Blackford Analysis, and Aidoc. Intelerad has no public REST API — it operates entirely through standard DICOM routing. Typical result formats are DICOM SR (structured report, machine-readable findings) and GSPS (visual overlays on source images), often both sent together.

---

## Requirements

### Destination Configuration UI

- R1. The `DestinationForm` must show protocol-specific connection fields conditionally based on the selected protocol:
  - **cstore**: AE title (required, max 16 chars), host (required, IP or FQDN), port (required, 1–65535), TLS required toggle.
  - **dicomweb** and **rest**: endpoint URL (required, HTTPS), auth type selector (none / api_key / bearer_token), credentials field (conditional on auth type).
- R2. The form must expose result configuration fields for all protocols: `return_method` (choices: `dicom_cstore`, `webhook`, `poll`, `none`), `expected_result_format` (choices: `auto`, `dicom_sr`, `dicom_gsps`, `dicom_seg`, `json`), `result_timeout_hours` (numeric, default 24).
- R3. When `return_method = webhook`, the form must show a `webhook_secret` field (used to sign inbound result payloads). The field displays "**REDACTED**" for non-admin users, matching the existing credentials masking pattern.
- R4. The destination detail row in the destinations list must show a summary of connection info appropriate to the protocol (e.g., "AE: VENDOR_AI @ 10.0.1.5:11112" for C-STORE, truncated endpoint URL for DICOMweb/REST).
- R5. Validation: host must not be a private/loopback IP for cstore (SSRF prevention); AE title must be 1–16 chars, no spaces; port must be 1–65535. The gateway already enforces these — the form must surface clear error messages from the API.

### Result Inbound Reception (DICOM SCP)

- R6. The DICOM SCP must accept inbound C-STORE associations from **configured vendor AE titles** (the `ae_title` stored on the matching `ai_destination`). Associations from unknown AE titles that are not in `ai_destinations` must be accepted normally for patient studies (existing behaviour) but flagged as `unknown_vendor` in the audit log if they arrive on a vendor-like SOP class.
- R7. When the SCP receives a DICOM object with a SOP Class that indicates an AI result — DICOM SR (`1.2.840.10008.5.1.4.1.1.88.*`), GSPS (`1.2.840.10008.5.1.4.1.1.11.1`), SEG (`1.2.840.10008.5.1.4.1.1.66.4`) — it must look up the `Study Instance UID` in the `studies` table to find the matching `alias_id`.
- R8. On a successful match, the SCP must store the result SOP file(s) in MinIO under `anonymised/{org}/{alias_id}/results/{sop_uid}.dcm`, update the study `status` to `ai_result_received`, and enqueue a `result_jobs` job.
- R9. If no matching `alias_id` is found for the Study Instance UID (e.g., a study not in this platform's records), the SOP must be accepted (C-STORE success response) but logged as `result_unmatched` in the audit log without storage.
- R10. Private tags must be preserved in stored result files (they carry vendor-specific AI metadata that the re-identification step must not strip).

### Result Re-identification and Hospital PACS Delivery

- R11. The `result_engine` worker must process `result_jobs`: load result SOP files from MinIO, fetch original PHI from the Secure Ledger by `alias_id`, re-inject PHI into DICOM tags (PatientName, PatientID, StudyDate, AccessionNumber, etc.) while leaving the AI-specific SR/GSPS content intact.
- R12. After re-identification, by default the result engine must C-STORE the re-identified result files to the **source AE** of the original study (the calling AE title, host, and port recorded when the study was first received by the SCP).
- R13. Per-routing-rule override: each routing rule gains a `result_return_enabled` boolean (default: true) and an optional `result_return_ae_override` (AE title, host, port). When the override is set, results for studies matched by that rule go to the override AE instead of the source AE.
- R14. If `result_return_enabled = false` on the matched routing rule, re-identified result files are stored in MinIO `processed/` but not C-STORed anywhere. The study status transitions to `ai_result_available` and admins can download results from the dashboard.
- R15. On delivery success, study status transitions to `ai_result_delivered`. On delivery failure after all retries, status transitions to `ai_result_failed` and an audit event `result_delivery_failed` is emitted.

### Routing Rule Result Configuration (Dashboard)

- R16. The routing rule create/edit form (`RuleBuilder`) must expose:
  - `result_return_enabled` toggle (default on).
  - `result_return_ae_override` section (AE title, host, port fields) — shown only when `result_return_enabled` is on; collapsed by default with a "Customise result destination" expander.
- R17. The routing rules list must show a "→ PACS" badge on rules where `result_return_enabled = true`, and a "results off" indicator on rules where it is false.

### Audit Log

- R18. New audit event types: `ai_result_received` (result SOP arrived and matched), `result_unmatched` (no alias found), `ai_result_reidentified`, `ai_result_delivered`, `ai_result_failed`.
- R19. `ai_result_received` audit events must be filterable in the audit log UI as an incident filter chip alongside `assurance_blocked` and `forwarding_failed`.

### Dashboard Study Detail

- R20. The study detail page must show an "AI Results" section when the study status is `ai_result_received`, `ai_result_available`, `ai_result_delivered`, or `ai_result_failed`:
  - Result type badges (SR / GSPS / SEG) listing which result object types were received.
  - Delivery status (delivered to PACS / available for download / failed with error detail).
  - If `result_return_enabled = false`, a download button for re-identified result files (ZIP).

---

## Success Criteria

- Creating a C-STORE destination requires AE title, host, and port — the form validates them and the forward engine can open a DICOM association with the stored values.
- When a vendor AI C-STOREs an SR object back to our SCP using the original Study Instance UID, the SCP stores it, the result engine re-identifies it, and it arrives at the hospital PACS AE within 60 seconds of the vendor completing delivery.
- A routing rule with `result_return_enabled = false` keeps re-identified results in MinIO and never C-STOREs them — no regression on the existing deliver path.
- All inbound result events appear in the audit log with alias_id, SOP class, and matched routing rule name.

---

## Scope Boundaries

- DICOMweb STOW-RS inbound result delivery (vendor POSTing to our gateway) is out of scope for MVP — C-STORE back to our SCP covers the Intelerad/Blackford/Aidoc use cases.
- Vendor result polling (our platform calls vendor REST endpoint to fetch results) is out of scope.
- HL7 / FHIR result delivery to EHR is out of scope.
- Parsing or rendering the content of DICOM SR (e.g., extracting measurements for dashboard display) is out of scope — result files are treated as opaque DICOMs.
- Multi-vendor result aggregation (waiting for results from multiple AI vendors before delivering) is out of scope.

---

## Key Decisions

- **C-STORE back to SCP as the result inbound mechanism**: Industry standard used by all enterprise PACS-connected AI vendors (Intelerad, Blackford, Aidoc). No public Intelerad REST API exists; DICOM is the only integration path.
- **Results identified by Study Instance UID**: The vendor's AI system preserves the original Study Instance UID on result objects — this is how we correlate results to alias_id without exposing PHI to the vendor.
- **Default result delivery is to the source AE**: Eliminates configuration overhead for the common case; per-rule override handles workflows where results go to a different PACS or department.
- **Result files stored in `anonymised/` bucket, not `originals/`**: Results from the vendor are anonymised DICOM objects — they belong alongside the anonymised source files, not the PHI originals.
- **`result_return_enabled` defaults to true**: Re-identifying and delivering results to PACS is the core clinical value of this pipeline; opt-out is safer than opt-in.

---

## Dependencies / Assumptions

- The SCP's `EVT_C_STORE` handler can inspect the SOP Class UID before accepting to branch into result vs patient study logic.
- The `studies` table has a `study_instance_uid` index — the result lookup by Study Instance UID must be fast (< 5ms).
- The `source_ae_title`, `source_host`, and `source_port` of the original C-STORE association are already stored on the `studies` row (to be confirmed during planning).
- The `result_engine` currently handles re-identification for the restore workflow — the new result delivery path reuses the same Secure Ledger PHI fetch and re-injection logic but outputs to a different delivery target (PACS C-STORE instead of ZIP download).
- The `routing_rules` table needs two new columns: `result_return_enabled` (boolean, default true) and `result_return_ae_override` (jsonb, nullable — stores `{ae_title, host, port}`).

---

## Outstanding Questions

### Resolve Before Planning
_(none — all product decisions resolved)_

### Deferred to Planning

- [Affects R6][Technical] Confirm whether `source_ae_title`, `source_host`, `source_port` are already stored on the `studies` table, or whether a new column is needed.
- [Affects R7][Technical] Determine whether the SCP's pynetdicom handler can inspect SOP Class UID before writing to MinIO, or whether all SOP classes must be accepted first and then classified.
- [Affects R11][Technical] Confirm whether the existing `result_engine` re-identification logic (for restore workflow) can be reused as-is, or whether a separate code path is needed for AI result re-identification.
- [Affects R12][Technical] Confirm whether a C-STORE SCU is already available in the result_engine or dicom_scp codebase for delivering results to the hospital PACS.
- [Affects R13][Technical] Decide whether `result_return_ae_override` is best stored as JSONB on `routing_rules` or as a reference to a new `pacs_endpoints` table (which could be reused for future HL7 delivery config).
- [Affects R7][Needs research] Enumerate all DICOM SR SOP class UIDs (TID 1500 Measurement Report, Enhanced SR, Comprehensive SR) to ensure the result detection filter is complete.

## Next Steps

→ `/ce:plan` for structured implementation planning
