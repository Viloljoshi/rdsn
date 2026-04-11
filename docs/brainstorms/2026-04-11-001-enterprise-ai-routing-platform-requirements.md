---
date: 2026-04-11
topic: enterprise-ai-routing-platform
---

# Enterprise AI Routing & Anonymization Platform

## Problem Frame

Hospitals and diagnostic centers need to send medical imaging studies to third-party AI vendors (e.g., lung nodule detection, stroke scoring, tumor segmentation) for analysis. However, they cannot send PHI-containing DICOM data outside their network. The current platform handles anonymization and restore, but lacks the outbound routing, AI result return loop, configurable anonymization profiles, and compliance features needed to sell this as a product to hospitals.

**Target buyer:** Hospital IT administrators and radiology department heads at hospitals and diagnostic companies who want to integrate third-party AI analytics without building custom software or exposing PHI.

**Core value proposition:** Install on-premise, configure via dashboard, and anonymized studies automatically flow to AI vendors. Results come back re-identified to the hospital PACS — zero custom code from the hospital.

## Requirements

**Routing Engine**

- R1. Hospital admin can create declarative routing rules that match inbound studies based on DICOM tag values (Modality, Body Part Examined, Study Description, Referring Physician, Institution Name). A single rule can specify conditions on multiple tags with implicit AND logic (e.g., Modality=CT AND BodyPartExamined=CHEST)
- R2. Each routing rule maps to one AI vendor destination and one anonymization profile
- R3. Routing rule evaluation happens BEFORE anonymization, on the original inbound study metadata. When a study matches a rule, the platform anonymizes it with the attached profile and forwards it to the destination automatically
- R4. Rules have priority ordering; the first matching rule wins. A study that matches no rules follows the existing default pipeline (anonymize with the "Strict" preset profile and store, no forwarding)
- R5. Rules are managed via the dashboard UI: tag selection from a fixed dropdown of the 5 supported tags, value input (free text with known-value autocomplete for Modality), destination picker, anonymization profile picker, enabled/disabled toggle. Rules are reordered via up/down arrow buttons (accessible, no drag-and-drop dependency)
- R6. Rule configs must store tag/value conditions as structured data (not free-form strings) so they can be extended with OR logic in future versions

**Anonymization Profiles**

- R7. Support configurable anonymization profiles based on DICOM PS3.15 Part 15 options: Basic Confidentiality Profile (baseline), Retain Longitudinal Temporal Information (date offsets), Retain Patient Characteristics (age, sex, height, weight), Retain Safe Private Tags (non-identifying vendor tags)
- R8. Each profile specifies per-tag actions: Keep, Remove, Replace (with dummy value), or Offset (for dates)
- R9. Profiles are created and edited in the dashboard and attached to routing rules (one profile per destination)
- R10. The platform ships with 3 built-in preset profiles: "Strict" (Basic Profile only), "AI-Friendly" (retains temporal + patient characteristics), "Research" (retains temporal + patient characteristics + safe private tags). Admins can clone and customize these.
- R11. Anonymized studies must set Patient Identity Removed (0012,0062) = YES and populate De-identification Method Code Sequence (0012,0064) with the applicable DICOM codes (113100, 113106, 113108, 113111) to prove compliance to downstream systems

**Outbound Transmission (Egress)**

- R12. Support DICOMweb STOW-RS as an egress protocol for sending anonymized studies to cloud-native AI platforms and PACS systems
- R13. Support generic REST API upload (HTTPS POST with DICOM files as multipart or ZIP payload) for AI vendors with proprietary endpoints
- R14. Retain existing C-STORE SCU capability for sending to traditional DICOM destinations
- R15. Each AI vendor destination is configured with: protocol (DICOMweb / REST / C-STORE), endpoint URL or AE Title + host + port, authentication credentials (API key, OAuth2 client credentials, or mTLS certificate), retry policy (max retries, backoff interval), and a configurable result timeout (default: 24 hours — after which studies with no AI result are flagged as "overdue" in the dashboard)
- R16. Credentials for AI vendor destinations are stored encrypted (AES-256-GCM) in the database, never logged or exposed via API. All outbound egress and polling connections MUST use HTTPS (TLS 1.2+); HTTP-only URLs are rejected at configuration time. Destination URLs are validated against a deny-list of private IP ranges (RFC 1918, loopback, link-local, Docker internal DNS) to prevent SSRF
- R16a. When an egress transmission fails, the platform retries per the destination's retry policy. After retries are exhausted, the study is marked "forwarding_failed" and an alert is surfaced in the dashboard. Failed forwarding events are logged in the audit trail

**AI Return Loop (Inbound Results)**

- R17. The platform supports three inbound channels for receiving AI results, configurable per destination. Implementation priority: P0 = webhook, P1 = DICOM C-STORE, P2 = polling
  - **Webhook (P0)**: AI vendor POSTs results to `POST /api/v1/results/{alias_id}` with any Content-Type (DICOM, PDF, JSON, images, ZIP, multipart). The endpoint enforces per-destination authentication (HMAC signature verification via X-Webhook-Signature header, or per-destination bearer token). Requests failing authentication are rejected with 401. Maximum payload size is configurable (default: 500 MB); payloads exceeding the limit are rejected with 413
  - **DICOM C-STORE (P1)**: AI vendor C-STOREs DICOM results to a dedicated AE Title (e.g., AI_RESULTS_SCP) separate from the primary ingest AE Title. The SCP validates the calling AE Title against configured AI vendor destinations before routing to the re-identification pipeline
  - **Polling (P2)**: The platform periodically calls the AI vendor's API to check for and download completed results
- R18. Each AI vendor destination is configured with: return method (webhook / dicom_cstore / poll / none), expected result format (dicom / pdf / json / image / auto-detect), and for polling: URL template, interval, and authentication credentials (using the same AES-256-GCM encrypted storage as egress credentials, R16)
- R19. A normalizer layer detects the inbound format in priority order: (1) DICOM preamble if present, (2) file magic bytes, (3) Content-Type header — and converts to DICOM. Implementation priority: P0 = DICOM pass-through + store-raw-with-flag for unknown formats; P1 = PDF → DICOM Encapsulated PDF (SOP Class 1.2.840.10008.5.1.4.1.1.104.1); P2 = images (PNG/JPEG) → DICOM Secondary Capture and structured JSON → DICOM Structured Report (DICOM-SR). Unknown formats are stored raw and flagged for admin review in the Review Queue (R35)
- R20. When results are normalized to DICOM, the platform queries the Secure Ledger to retrieve original patient demographics, re-injects the true Patient ID, Patient Name, Accession Number, and Study Instance UID into the result DICOM dataset (tag morphing)
- R21. Re-identified results are pushed back to the hospital's PACS via C-STORE SCU, appearing alongside the original study in the radiologist's viewer
- R22. The full return-loop lifecycle is tracked in the audit log: result received, format detected/converted (if applicable), re-identified, delivered to PACS

**Study Status State Machine**

- R22a. The study status state machine (shared/study_status.py and DB CHECK constraint) must be extended with new states: `pending_review` (flagged for burned-in PHI check), `blocked` (admin rejected), `forwarding` (egress in progress), `forwarded` (sent to AI vendor, awaiting results), `results_received` (AI results arrived), `forwarding_failed` (egress retries exhausted). These compose with the existing pipeline as branches after `anonymised`, not a replacement of the existing linear chain. The existing `delivered` → `restoring` → `restored` path remains for the manual restore workflow
- R22b. Studies forwarded to AI vendors that have not received results within the configured result timeout (R15, default 24 hours) are flagged as "overdue" in the dashboard and optionally trigger an audit log alert

**Access Control**

- R22c. All CRUD operations on AI vendor destinations, routing rules, and anonymization profiles require admin role. Review queue approve/reject actions require admin role. Readonly users can view destinations (credentials masked), rules, profiles, and the review queue but cannot modify them

**Burned-In PHI Detection**

- R23. Studies from modalities known to embed PHI in pixel data (Ultrasound, Secondary Capture, Nuclear Medicine) are automatically flagged before forwarding to any AI vendor destination
- R24. Flagged studies enter a "pending review" hold state and are not forwarded until a hospital admin approves or rejects them in the dashboard
- R25. The dashboard provides a review queue showing flagged studies with a preview thumbnail, the matched routing rule, and approve/reject actions
- R26. Approved studies proceed through the routing pipeline. Rejected studies are marked as "blocked" and not forwarded

**Compliance & Audit**

- R27. The anonymization engine validates that all DICOM tag-level PHI attributes from the PS3.15 Basic Confidentiality Profile have been removed or replaced before marking a study as anonymised. Studies failing this post-anonymization check are blocked from forwarding and flagged for admin review. (Note: HIPAA Safe Harbor's 18 identifiers include non-DICOM-tag concepts like geographic data, phone numbers, and biometric identifiers — these are addressed by pixel PHI detection (R23) and metadata scrubbing respectively, not by a single validation pass)
- R28. Audit log entries for external transmissions include: destination name, protocol used, timestamp, anonymization profile applied, and success/failure status
- R29. Support configurable data retention policies: auto-delete anonymized studies and mapping data after a configurable period (default: purpose-served, admin-configurable). Studies with pending or in-progress AI result return loops (status: forwarded, results_received) are exempt from retention deletion — retention countdown begins only after the study reaches a terminal state
- R30. Data erasure events are logged immutably in the audit trail
- R31. The dashboard provides a filtered audit log view showing failed authentication attempts and data access events, sortable by timestamp and event type, to support manual incident investigation for DPDP Act 72-hour breach notification and HIPAA incident response. (Automated anomaly detection deferred to future version)

**Dashboard & Configuration UI**

- R31a. New dashboard sections are grouped under a collapsible "AI Routing" parent in the sidebar navigation. Sub-items: AI Destinations, Routing Rules, Anonymization Profiles. The Review Queue is a separate top-level sidebar item with a badge count showing pending items. The existing Studies, Audit Log, and Settings items remain unchanged
- R32. New dashboard section: "AI Destinations" — CRUD for AI vendor destinations with connection testing (verify endpoint is reachable, authentication works)
- R33. New dashboard section: "Routing Rules" — create, edit, reorder, enable/disable routing rules
- R34. New dashboard section: "Anonymization Profiles" — create from preset, customize per-tag actions, preview which tags will be kept/removed/replaced
- R35. New dashboard section: "Review Queue" — list of flagged studies pending approval for burned-in PHI review
- R36. Existing study detail page shows forwarding status: which destination it was sent to, whether AI results have been received, and delivery status of re-identified results back to PACS

## Success Criteria

- A hospital admin can configure a routing rule, an anonymization profile, and an AI vendor destination entirely through the dashboard with no code or CLI commands
- Anonymized studies matching a routing rule that are not held for burned-in PHI review are automatically forwarded to the configured AI vendor within 60 seconds of anonymization completing
- AI results received via webhook or polling are re-identified and delivered to the hospital PACS within 30 seconds of receipt
- Studies from US/SC/NM modalities are held for review and never forwarded without explicit admin approval
- Post-anonymization validation blocks any study where DICOM tag-level PHI attributes from PS3.15 Basic Confidentiality Profile are still present
- The entire flow is auditable: every anonymization, forwarding, result receipt, re-identification, and PACS delivery event appears in the audit log

## Scope Boundaries

- **Not in scope:** Cloud control plane, multi-site management, centralized SaaS dashboard. Each hospital gets its own on-premise instance
- **Not in scope:** ABDM integration (ABHA ID, HIP/HIU certification, FHIR bundles). Future roadmap
- **Not in scope:** ML-based pixel de-identification (CNN/OCR for burned-in text detection). V1 uses flag-and-hold by modality type
- **Not in scope:** OR logic in routing rules. V1 supports AND conditions within a single rule (e.g., Modality=CT AND BodyPart=CHEST); OR across rules is achieved via multiple rules with priority ordering. Full expression trees are a follow-up
- **Not in scope:** HL7/FHIR message generation from AI results. V1 pushes DICOM objects back to PACS only
- **Not in scope:** Kubernetes deployment manifests. V1 ships as Docker Compose; K8s is a follow-up
- **Not in scope:** SSO/LDAP authentication. V1 uses existing JWT auth; enterprise auth is a follow-up

## Key Decisions

- **On-premise deployment only:** No cloud control plane. Simplifies compliance (all data stays in hospital network until anonymized), eliminates multi-tenant SaaS complexity, and matches buyer expectations. Each hospital gets its own Docker Compose instance
- **Database-encrypted credential storage:** AI vendor credentials (API keys, OAuth2 secrets, mTLS certs) stored AES-256-GCM encrypted in the database, same proven pattern as the Secure Ledger. Self-contained, no external vault dependency for v1
- **DICOMweb STOW-RS + REST API for egress:** Covers both cloud-native PACS (Google Healthcare, AWS HealthLake, Intelerad) and proprietary AI vendor APIs. C-STORE SCU retained for traditional DICOM destinations
- **Flag-and-hold for pixel PHI:** Avoids the complexity and GPU dependency of ML-based pixel redaction while eliminating compliance liability. Manual review adds friction but is acceptable for v1 volumes
- **Configurable profiles per destination:** Different AI models need different metadata. A lung AI needs patient age/sex; a research dataset needs temporal offsets. One-size-fits-all anonymization would break downstream AI models or strip too much
- **Webhook + polling for AI return:** AI vendor ecosystem is fragmented — some push results, some require polling. Supporting both maximizes compatibility

## Dependencies / Assumptions

- The existing Secure Ledger (PHI vault) and restore workflow provide the foundation for the AI return loop's re-identification step. Note: the Secure Ledger may need to additionally capture AccessionNumber (0008,0050) which is not currently extracted during anonymization
- Configurable anonymization profiles (R7-R10) require a rewrite of the existing anonymise() function, which currently hardcodes 36 tags with walk-and-delete. The new profile engine replaces this with configurable per-tag actions (Keep/Remove/Replace/Offset). This is a core code change, not an extension
- The existing _maybe_enqueue_deliver() in the anon engine (which evaluates auto_send_mode after anonymization) is the integration point for routing rule evaluation. The new rule engine replaces the current mode-based logic
- Routing rules, AI destinations, and anonymization profiles require new dedicated database tables (ai_destinations, routing_rules, anon_profiles) with proper foreign keys and constraints — the existing platform_settings key-value store is inadequate for this relational data
- The platform host must have outbound HTTPS connectivity to configured AI vendor endpoints. Hospital IT must configure appropriate firewall rules or proxy access. HTTP_PROXY/HTTPS_PROXY environment variable support should be considered
- AI vendor APIs are HTTPS-based and support at minimum one of: DICOMweb STOW-RS, multipart file upload, or ZIP upload

## Outstanding Questions

### Deferred to Planning

- [Affects R12] [Needs research] What DICOMweb STOW-RS client library works best with pydicom and the existing stack? (e.g., dicomweb-client, requests-based custom implementation)
- [Affects R7, R8] [Technical] How should anonymization profiles be stored — as JSON blobs in a new profiles table, or as YAML config files on disk?
- [Affects R17] [Technical] Should the webhook endpoint live on the gateway (port 8000) or on a separate listener service to isolate external-facing attack surface?
- [Affects R18] [Technical] Polling engine architecture — should it be a new worker service consuming a `poll_jobs` queue, or a background task within an existing service?
- [Affects R23] [Needs research] Is the Burned In Annotation tag (0028,0301) reliably populated across common modalities, or do we need to flag purely by Modality tag?
- [Affects R20] [Technical] For tag morphing of AI results, can we reuse the restore engine's re-identification logic, or does the different input format (DICOM-SR vs. raw DICOM) require a separate code path?
- [Affects R19] [Needs research] What pydicom APIs are needed to create DICOM Encapsulated PDF and Secondary Capture objects from non-DICOM input?
- [Affects R17] [Technical] Confirm that a dedicated AE Title for AI result C-STORE inbound (as specified in R17) can be implemented within the existing pynetdicom SCP configuration, or whether a second SCP process is needed

## Next Steps

→ `/ce:plan` for structured implementation planning
