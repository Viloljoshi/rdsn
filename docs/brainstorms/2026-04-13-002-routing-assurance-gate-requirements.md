---
date: 2026-04-13
topic: routing-assurance-gate
---

# Assurance Gate for AI Routing Pipeline

## Problem Frame

The enterprise AI routing platform (see `2026-04-11-001`) forwards anonymised studies to third-party AI vendors. Hospitals need confidence that studies leaving the platform contain no residual PHI — not just that the anonymisation step ran, but that it actually removed all critical tags. Different vendors carry different trust levels; some routing rules may require strict validation while others do not.

Rather than a standalone proxy service, assurance is built into the routing pipeline as a configurable gate on each routing rule. The forward engine already holds the anonymised DICOM bytes at exactly the right moment to check them before transmission.

## Updated Data Flow

```
Anon Engine (existing)
      │  study anonymised, enqueued
      ▼
Forward Engine
      │
      ├─ routing rule matched (existing)
      │
      ├─ [if rule.assurance_enabled = true]
      │     load each SOP file from MinIO
      │     validate PS3.15 tags (3-tier: absent / empty / non-empty)
      │     FAIL → status = blocked, audit event, alert, STOP
      │     PASS → continue
      │
      └─ C-STORE / DICOMweb / REST to AI destination (existing)
```

## Requirements

**Routing Rule Configuration**
- R1. Each routing rule gains an `assurance_enabled` boolean field (default: false). When true, the forward engine runs PHI validation before transmitting the study to the AI destination.
- R2. Each routing rule with `assurance_enabled = true` gains an optional `assurance_alert_webhook` URL field. When set, a POST is sent to this URL on any block event. This is separate from the destination's general retry/alert config so that compliance teams can receive assurance alerts independently.
- R3. The routing rule create/edit UI (dashboard) exposes the assurance toggle and webhook URL field when creating or editing a rule.

**Validation Logic**
- R4. When assurance is enabled for a rule, the forward engine validates every SOP instance in the study against all 39 DICOM PS3.15 Basic Confidentiality Profile tags before any transmission.
- R5. Validation uses a 3-tier check per tag: **absent** (clean) | **present and empty/zero-length** (compliant — valid PS3.15 Z-action) | **present with non-empty content** (violation). Only the third state is a hard violation.
- R6. Known dummy replacement values — `ANONYMOUS`, `UNKNOWN`, `^^^^^`, `00000000` for dates, zero-length UIDs — MUST be treated as compliant, not violations.
- R7. Private tags, when present, are flagged as a **warning** (recorded in audit, does not block the study). The audit record notes their presence.
- R8. Validation MUST use `stop_before_pixels=True` — pixel data is never loaded during the assurance check.

**Block Behaviour**
- R9. If any SOP instance fails validation, the entire study is blocked. The study status transitions to `blocked`. No SOP instances from that study are transmitted to the AI destination.
- R10. The block reason — list of violated tag keyword names per failing SOP instance — is stored in the audit log as structured data (not free text).
- R11. If `assurance_alert_webhook` is configured on the rule, the forward engine fires a POST to that URL with: timestamp, alias_id, destination name, routing rule name, violated tag names, and a human-readable summary.
- R12. Blocked studies remain accessible in the dashboard with the violation detail visible on the study detail page. An admin can manually re-trigger forwarding after the source issue is remediated (re-queues the study through the same routing rule).

**Audit Log**
- R13. Every study that passes or fails assurance produces an audit event: `assurance_passed` or `assurance_blocked`. Both include the routing rule name, destination name, and for blocks, the full violation list.
- R14. Assurance events are queryable in the existing audit log UI with `assurance_blocked` available as an incident filter chip alongside the existing `forwarding_failed` and `validation_failed` filters.

**Dashboard**
- R15. The study detail page shows assurance status when the matched routing rule has assurance enabled: a green "Assurance: Passed" badge or a red "Assurance: Blocked — [tag list]" badge.
- R16. The AI Destinations list and Routing Rules list show a shield icon on rows where assurance is active, so admins can see at a glance which pipelines are gated.

## Relationship to Standalone Assurance SCP

The previous brainstorm (`2026-04-13-001-dicom-assurance-scp`) describes a standalone DICOM SCP proxy for the case where an **external** system (e.g. vendor's own PACS) performs the anonymisation and this platform is not in the pipeline. That use case remains valid and separate.

This document covers the case where **this platform** anonymises the study and the assurance check is an inline gate in the forward engine. Both can coexist: the standalone SCP catches vendor-anonymised inbound studies; the routing assurance gate catches this platform's own anonymised outbound studies.

## Success Criteria

- A routing rule with `assurance_enabled = true` blocks any study where a non-empty PS3.15 tag is present after anonymisation, and the block appears in the audit log with tag-level detail.
- A routing rule with `assurance_enabled = false` (default) forwards studies exactly as before — no regression in the existing pipeline.
- A study with a PS3.15 tag set to empty string or zero-length value passes assurance (compliant PS3.15 Z-action).
- The dashboard shows assurance pass/block status on the study detail page for rules with assurance enabled.
- An admin receives the `assurance_alert_webhook` POST within 5 seconds of a block event.

## Scope Boundaries

- Pixel-burned PHI detection is out of scope (covered by R23-R26 of the main enterprise routing requirements — flag-and-hold by modality).
- Assurance does not re-anonymise the study — it validates and either passes or blocks. Remediation is upstream.
- Per-tag override of strictness (e.g. "allow PatientAge to be non-empty") is out of scope for MVP — the full PS3.15 tag set is always checked.
- Assurance on studies that did not pass through this platform's anon engine (e.g. studies already marked `anonymised` by an external upload) is not covered by this feature.

## Key Decisions

- **Per routing rule, not per destination**: Different routing rules pointing to the same destination may carry different assurance requirements. A rule for a trusted vendor may not need assurance; a rule for a new vendor may require it. Rule-level granularity avoids forcing assurance on all traffic to a destination when only one modality/workflow requires it.
- **Gate in forward engine, not anon engine**: The anon engine already runs a PS3.15 check (R27 of the main requirements). The assurance gate is a second, independent check in the forward engine — specifically to catch any drift between anonymisation and transmission, and to provide per-destination evidence for compliance reporting.
- **Warning not block for private tags**: Hard-blocking on private tags would reject studies from vendors who use private blocks for non-PHI metadata. The audit record captures presence; the admin decides whether to investigate.

## Dependencies / Assumptions

- The forward engine has access to the anonymised DICOM files via MinIO at forwarding time.
- The existing `validate_phi_removed()` function (anon_engine/validation.py) provides the core check logic; it needs to be enhanced with the 3-tier empty-value logic (R5, R6) and moved to the shared package so the forward engine can import it without a circular dependency.
- The `routing_rules` table needs two new columns: `assurance_enabled` (boolean, default false) and `assurance_alert_webhook` (text, nullable).
- The study status `blocked` already exists in the state machine.

## Outstanding Questions

### Resolve Before Planning
_(none)_

### Deferred to Planning
- [Affects R5, R6][Needs research] Enumerate VR-specific empty-value patterns for all DICOM VRs used by PS3.15 tags (DA, TM, PN, LO, SH, UI, CS, LT) to confirm the compliant-value list in R6 is complete.
- [Affects R4][Technical] Confirm that `validate_phi_removed()` is fast enough for inline use in the forward engine (target: < 500ms per study of 200 SOPs). If not, consider running validation in a separate thread before C-STORE association setup.
- [Affects R12][Technical] Re-trigger forwarding mechanism — should blocked studies re-enter the `anon_jobs` queue or `deliver_jobs` queue after admin action?

## Next Steps

→ `/ce:plan`
