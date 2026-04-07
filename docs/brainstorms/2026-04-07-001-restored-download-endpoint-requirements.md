---
date: 2026-04-07
topic: restored-download-endpoint
---

# Restored DICOM Download Endpoint

## Problem Frame

After a client uploads a processed ZIP and the Restore Engine re-injects PHI, the study reaches `restored` status and the file sits in MinIO at `processed/{org_id}/{alias_id}/restore.zip`. There is currently no way for the client to retrieve it — the REST API has no endpoint to download restored files. Clients have no way to complete the restore workflow.

## Requirements

**Download Endpoint**
- R1. `GET /studies/{alias_id}/restored` streams the restored ZIP file from MinIO to the client.
- R2. The endpoint requires a valid JWT; requests without a valid token return 401.
- R3. The endpoint returns 404 (not 403) when the `alias_id` does not exist or belongs to a different org — consistent with the existing `GET /studies/{alias_id}` pattern.
- R4. The endpoint returns 404 if the study status is not `restored`.
- R5. The response streams the existing `processed/{org_id}/{alias_id}/restore.zip` object directly from MinIO without buffering the entire file in memory.
- R6. The response includes `Content-Disposition: attachment; filename="study_{alias_id}_restored.zip"` and `Content-Type: application/zip`.
- R7. If the study row exists and status is `restored` but the ZIP is missing from MinIO, the endpoint returns 404 with error code `file_not_found`.

**Audit**
- R8. A successful download emits a `study.restored_downloaded` audit event (org_id, alias_id, actor from JWT).

## Success Criteria

- A client can complete the full restore loop: upload ZIP → poll status → download restored ZIP.
- The endpoint is consistent with `GET /studies/{alias_id}/anonymised` in auth, error format, and streaming behaviour.

## Scope Boundaries

- No status change on download — `restored` is the terminal state; no transition exists after it.
- No re-zipping — the restore.zip written by the Restore Engine is served as-is; individual file enumeration is not required.
- No signed URL / redirect approach — direct streaming is consistent with the existing anonymised download.

## Key Decisions

- **Strict status check (`restored` only)**: Return 404 if the study is not in `restored` status. Clients know the status is available via `GET /studies/{alias_id}` before attempting the download.
- **Stream existing ZIP directly**: Unlike the anonymised endpoint (which enumerates and re-zips individual `.dcm` files), the restored endpoint streams the single pre-built ZIP — simpler and lower latency.
- **No status transition on download**: The state machine has no state after `restored`; re-downloads are implicitly allowed without any conditional update logic.

## Dependencies / Assumptions

- The Restore Engine always writes to `processed/{org_id}/{alias_id}/restore.zip` before setting status to `restored`. If this invariant is violated, R7 provides a safe fallback.

## Next Steps

→ `/ce:plan` for structured implementation planning
