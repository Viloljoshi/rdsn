---
date: 2026-04-14
topic: assurance-gate-hardening
---

# Assurance Gate Hardening

## Problem Frame

A code review of the shipped assurance gate implementation identified four gaps. One
is a functional correctness bug (PHI in nested sequences passes the gate undetected),
one is a false-positive bug (correctly anonymised files are incorrectly flagged as
violations), one is an operational dead-end (blocked studies have no recovery path
without manual Redis intervention), and one is a documentation gap (private tag scope
limitation is undocumented). The platform is adequate for demo use; these fixes are
required before any production compliance claim.

Source: assurance gate code review findings (2026-04-14).

---

## Requirements

**Correctness — Sequence Walking**

- R1. `assess_phi_tags()` in `packages/shared/shared/validation.py` MUST recurse into
  nested DICOM sequences when checking PS3.15 tags. The current implementation only
  checks top-level dataset tags; PHI inside sequences such as
  `RequestedProcedureSequence`, `ReferencedStudySequence`, and
  `ReferencedPatientSequence` is invisible to the gate. The fix mirrors the approach
  already used by `anonymise.py`, which applies `ds.walk()` to reach all nested
  elements. A violation found at any nesting depth within a SOP instance constitutes a
  hard violation for that instance.

**Correctness — Dummy Value False Positives**

- R2. `_KNOWN_DUMMY_STRINGS` in `packages/shared/shared/validation.py` MUST be kept
  in sync with `_VR_DUMMY_VALUES` in `services/anon_engine/anon_engine/anonymise.py`.
  The following values written by the anon engine are currently absent from the dummy
  list and cause false positives on correctly anonymised files:
  - `"19000101"` (DA — date dummy)
  - `"19000101000000.000000"` (DT — datetime dummy)
  - `"anonymous^anonymous"` (PN — `ANONYMOUS^ANONYMOUS` after lowercasing)
  - `"000000.000000"` (TM — the 6-decimal-place variant written by `_VR_DUMMY_VALUES`)
  - `"000y"` (AS — age dummy `000Y` after lowercasing)
  - `"anon"` (SH — short-string dummy)
- R3. The two files MUST reference a **single source of truth** for the dummy-value
  list going forward. Either: (a) `_VR_DUMMY_VALUES` is imported by the shared
  validation module and the dummy set is derived from it programmatically, or (b) a
  shared constant in `packages/shared` is imported by both files. Duplicating the list
  is explicitly disallowed — a future addition to `_VR_DUMMY_VALUES` that is not
  reflected in `_KNOWN_DUMMY_STRINGS` would silently reintroduce false positives.

**Operational — Unblock Recovery Path**

- R4. A new admin-only endpoint `PATCH /studies/{alias_id}/unblock` MUST be added to
  the gateway. It accepts no request body. On success it transitions the study status
  from `blocked` to `received` and re-enqueues the study into `ANON_JOBS` (re-entering
  full anonymisation, not just re-forwarding — this ensures any upstream fix to the
  anonymisation step is applied before the next forwarding attempt). The endpoint
  returns 200 with `{"alias_id": "...", "status": "received"}` on success, 404 if the
  alias is not found, and 409 if the current status is not `blocked`.
- R5. The endpoint is accessible to the `admin` role only. A `readonly` user MUST
  receive 403.
- R6. The dashboard study detail page MUST show an **Unblock** button on any study
  with status `blocked`. Clicking it calls the unblock endpoint and refreshes the
  status badge. The button is hidden for all other statuses and for readonly users.

**Documentation — Private Tag Scope Limitation**

- R7. The compliance runbook (`docs/demo/DEMO_RUNBOOK.md`) MUST include an explicit
  note in its "Known Limitations" section documenting that:
  - Private tag warnings log hex group IDs only, not element content or byte length.
  - Known high-risk vendor private groups (GE `0x0009`, Siemens `0x0019`/`0x0021`)
    may embed `PatientID` or `PatientName` in plain text inside those groups.
  - The non-blocking behavior is intentional — hard-blocking on private tags would
    produce an unacceptable false-positive rate.
  - An admin who sees a private tag warning for a known high-risk group SHOULD
    investigate the raw file with `dcmdump` before clearing the study for forwarding.
  - This limitation must be cited explicitly in any production compliance attestation
    and mitigated by a vendor-specific allow-list or manual review process.

---

## Success Criteria

- A DICOM file with PHI inside `RequestedProcedureSequence` (e.g. a non-empty
  `PatientName` child tag) triggers a violation in the assurance gate and blocks the
  study. Before this fix it would pass.
- A correctly anonymised file with `PatientBirthDate = "19000101"` and
  `PatientName = "ANONYMOUS^ANONYMOUS"` passes the assurance gate with zero violations.
  Before this fix it would generate false-positive violations.
- A `blocked` study can be unblocked via the dashboard by an admin user. After
  unblocking, the study re-enters the anonymisation queue and progresses through the
  full pipeline. A `readonly` user does not see the Unblock button.
- The compliance runbook includes the private tag scope warning with specific vendor
  group IDs and explicit guidance for admins.

---

## Scope Boundaries

- R1 and R2 fix the shared validation module only. They do not change the anon engine's
  own `validate_phi_removed()` in `services/anon_engine/anon_engine/validation.py` —
  that file is legacy; the shared module is the authoritative implementation.
- The unblock endpoint (R4) re-queues into `ANON_JOBS` only. It does not accept a
  destination override or profile override — the original routing rule configuration
  applies on re-forward.
- Pixel-burned PHI detection remains out of scope (per the original requirements doc).
- Per-tag strictness overrides (allow a specific PHI tag to be non-empty) remain out
  of scope.
- Private tag content inspection (reading private element values to detect PHI) is
  explicitly out of scope — this would require vendor-specific parsers and is a
  separate capability.

---

## Key Decisions

- **Re-anonymise on unblock, not re-forward**: The unblock endpoint re-enters
  `ANON_JOBS` rather than `deliver_jobs`. This means the full anonymisation pass runs
  again. Rationale: if a study was blocked, there was a residual PHI problem. The most
  likely fix is a correction upstream (e.g. a PACS resend with corrected tags, or an
  anonymisation profile update). Re-anonymising catches whatever changed; re-forwarding
  only would skip the anonymisation fix.
- **Single source of truth for dummy values**: The false-positive bug (R2/R3) exists
  precisely because the dummy list and the dummy writer are duplicated. The fix must
  eliminate the duplication structurally, not just patch the immediate gap — otherwise
  the same drift will recur.
- **409 for non-blocked unblock attempt**: Returning 409 (Conflict) rather than 400
  (Bad Request) makes it clear the operation is valid but the current state prevents
  it — consistent with REST conventions for state-machine transitions.

---

## Dependencies / Assumptions

- `packages/shared/shared/validation.py` is the implementation used by the forward
  engine's assurance gate. The anon engine's `validation.py` is legacy and need not
  be updated for these fixes.
- The `blocked` study status already exists in the state machine
  (`packages/shared/shared/study_status.py`).
- The gateway RBAC middleware already enforces role-based access; the unblock endpoint
  follows the same admin-role guard pattern used by existing write endpoints.

---

## Outstanding Questions

### Resolve Before Planning
*(None — all product decisions resolved.)*

### Deferred to Planning
- [Affects R1][Technical] Confirm `ds.walk()` performance impact on the inline
  assurance check for large studies (200+ SOP instances). The anon engine uses
  `ds.walk()` in a batch worker context; the forward engine runs inline before
  C-STORE setup. If benchmarking shows > 500ms per study, run the walk in a thread
  before initiating the DICOM association.
- [Affects R3][Technical] Decide whether to derive `_KNOWN_DUMMY_STRINGS` from
  `_VR_DUMMY_VALUES` at import time (dynamic, always in sync) or define a shared
  constant set in `packages/shared` that both files import (explicit, requires
  discipline). Either satisfies R3.
- [Affects R6][Technical] Confirm that the study detail page already has a pattern for
  role-aware conditional rendering — use that pattern for the Unblock button visibility.

---

## Next Steps

→ `/ce:plan` for structured implementation planning
