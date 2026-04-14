---
date: 2026-04-14
topic: remove-rest-protocol
---

# Remove REST Protocol — Keep C-STORE and STOW-RS Only

## Problem Frame

The destination configuration UI currently exposes three protocol options: DICOM C-STORE,
DICOMweb (STOW-RS), and REST API. Research confirmed that no major clinical AI vendor uses
a generic REST (ZIP-over-HTTP) protocol — on-prem vendors use C-STORE and cloud platforms
use STOW-RS. The REST option creates confusion, is unsupported by real targets, and carries
dead code. Removing it simplifies the product and eliminates an unsupported code path.

## Requirements

**UI**
- R1. The protocol dropdown in the destination form shows exactly two options: `DICOM C-STORE` and `DICOMweb (STOW-RS)`.
- R2. The `Protocol` TypeScript type is updated to `'cstore' | 'dicomweb'` — `'rest'` is removed.
- R3. Any conditional logic in the form that branched on `protocol === 'rest'` is collapsed into the `dicomweb` path (they shared the same fields).

**Backend — Gateway**
- R4. `_VALID_PROTOCOLS` in the gateway destinations router is updated to `{"dicomweb", "cstore"}`.
- R5. Validation and connectivity-test branches that handled `"rest"` are merged into the `"dicomweb"` branch (identical logic) or removed where REST-only.

**Backend — Forward Engine**
- R6. The `send_rest` function is deleted from `egress.py`.
- R7. The `rest` dispatch branch and its import are removed from `main.py`; an unknown-protocol error is raised for any value that is not `dicomweb` or `cstore`.

**Database**
- R8. The `CHECK (protocol IN ('dicomweb', 'rest', 'cstore'))` constraint on `ai_destinations` is updated to `CHECK (protocol IN ('dicomweb', 'cstore'))`.
- R9. A migration script converts any existing rows with `protocol = 'rest'` to `protocol = 'dicomweb'` before the constraint is altered.

**Tests**
- R10. Test fixtures and cases in `test_destinations.py` that use `protocol = "rest"` are updated to use `"dicomweb"` or `"cstore"` as appropriate.

## Success Criteria

- The protocol dropdown in the UI shows only C-STORE and STOW-RS.
- Creating or updating a destination with `protocol = "rest"` returns a 422 error.
- All gateway and forward engine tests pass with no REST references.
- The database CHECK constraint rejects `"rest"` on insert/update.
- Existing `"rest"` rows are migrated to `"dicomweb"` without data loss.

## Scope Boundaries

- No changes to auth_type options or credential fields — those are shared with STOW-RS and untouched.
- No changes to C-STORE or STOW-RS behavior — this is pure removal, not modification.
- No UI or UX changes beyond removing the single dropdown option.
- AWS SigV4 auth support is out of scope (separate future work).

## Key Decisions

- **Migrate REST → STOW-RS**: Existing `protocol = 'rest'` rows become `dicomweb`. Rationale: both shared identical fields (endpoint_url, auth_type, auth_credentials), so conversion is lossless.

## Next Steps

→ `/ce:plan` for structured implementation planning
