---
date: 2026-04-03
topic: audit-log-full-lifecycle
---

# Audit Log — Full Study Lifecycle Events

## Problem Frame

The audit log page (`/audit`) is effectively empty during normal platform use. Only the restore engine records audit events (`study.restored`), which means the entire receive → anonymise flow leaves no audit trail. For a demo platform built around a compliance narrative, this is a significant gap — users see a blank audit log even after a successful end-to-end study flow.

## Requirements

- R1. When a DICOM study is received via C-STORE, a `study.received` audit event must be recorded, including the study's alias ID, org ID, and actor (the PACS AE title or source host).
- R2. When the anon engine successfully anonymises a study, a `study.anonymised` audit event must be recorded, including the alias ID and org ID.
- R3. The existing `study.restored` event (restore engine) remains unchanged.
- R4. When a user downloads the anonymised study via the gateway (`GET /studies/<id>/anonymised`), a `study.downloaded` audit event must be recorded, including the alias ID, org ID, and actor (from the authenticated JWT).

## Success Criteria

- After uploading a study and completing the full pipeline, the audit log page shows at minimum: `study.received`, `study.anonymised`, and `study.restored` entries for that study.
- After downloading an anonymised study from the dashboard, a `study.downloaded` entry appears.
- All events display the correct alias ID and timestamp in the audit table.

## Scope Boundaries

- No changes to the audit log service itself — it already accepts any event type string.
- No new audit event types beyond the four listed above.
- No changes to the audit log UI — the existing table renders any event type correctly.
- `study.downloaded` covers only the gateway anonymised-download endpoint, not the PACS simulator's proxy.

## Key Decisions

- **Include `study.downloaded`**: Low implementation cost, high compliance value — shows who accessed anonymised data and when.
- **actor for `study.received`**: Use the source AE title from the C-STORE request (already available in the DICOM SCP handler).
- **actor for `study.anonymised`**: Use the service name `"anon-engine"` since there is no human actor.
- **Failure behaviour**: Audit write failures must never block or fail the primary operation — log the error and continue (matching existing restore engine pattern).

## Next Steps
→ Proceed directly to work — scope is narrow, all requirements are concrete, no unknowns remain.
