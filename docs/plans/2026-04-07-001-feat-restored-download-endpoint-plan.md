---
title: "feat: Add GET /studies/{alias_id}/restored download endpoint"
type: feat
status: completed
date: 2026-04-07
origin: docs/brainstorms/2026-04-07-001-restored-download-endpoint-requirements.md
---

# feat: Add GET /studies/{alias_id}/restored download endpoint

## Overview

The restore workflow is currently incomplete — the Restore Engine writes a re-identified ZIP to MinIO but there is no API endpoint for the client to retrieve it. This plan adds `GET /studies/{alias_id}/restored`, closing the loop so clients can download the restored DICOM ZIP after `POST /studies/{alias_id}/restore` has been processed.

## Problem Frame

After a client uploads a processed ZIP and the Restore Engine re-injects PHI, the study reaches `restored` status and the file sits in MinIO at `processed/{org_id}/{alias_id}/restore.zip`. No download endpoint exists. The full restore loop — upload → poll status → download — cannot be completed without it. (see origin: `docs/brainstorms/2026-04-07-001-restored-download-endpoint-requirements.md`)

## Requirements Trace

- R1. `GET /studies/{alias_id}/restored` streams the restored ZIP from MinIO.
- R2. JWT required; no token → 401.
- R3. Missing or cross-org study → 404 `study_not_found` (not 403).
- R4. Status not `restored` → 404 `study_not_found`.
- R5. Stream `processed/{org_id}/{alias_id}/restore.zip` without memory buffering.
- R6. `Content-Disposition: attachment; filename="study_{alias_id}_restored.zip"`, `Content-Type: application/zip`.
- R7. File missing from MinIO despite `restored` status → 404 `file_not_found`.
- R8. Successful download emits `study.restored_downloaded` audit event.

## Scope Boundaries

- No status transition on download — `restored` is the terminal state; the DB is not updated.
- No re-zipping — `restore.zip` is already a ZIP; it is served as raw bytes directly.
- No signed URL / redirect — direct streaming, consistent with `GET /studies/{alias_id}/anonymised`.
- No Redis dependency — this endpoint pushes no queue jobs.

## Context & Research

### Relevant Code and Patterns

- **Mirror endpoint:** `download_anonymised` in `services/gateway/app/routers/studies.py` — ownership check, `_err()` for errors, `BackgroundTasks`, `StreamingResponse`.
- **MinIO streaming helper:** `_minio_chunks_generator(minio, bucket, key)` in the same file — reuse as-is; yields 64 KiB chunks, handles `close()` / `release_conn()`.
- **MinIO key for restored ZIP:** bucket `"processed"`, object key `f"processed/{org_id}/{alias_id}/restore.zip"` — confirmed in `upload_restore` and its tests.
- **Audit background task model:** `_mark_delivered` in `studies.py` — two separate `try/except` blocks (DB update then audit POST). For the restored endpoint, only the audit block is needed (no DB update).
- **Audit POST contract:** `POST {audit_log_url}/internal/events` via `httpx.AsyncClient(timeout=10.0)` with body `{event_type, org_id, alias_id, actor, outcome, metadata: {}}` — see `_mark_delivered` lines 211–232 and `audit_log/app/routers/events.py`.
- **`S3Error` handling:** Catch `minio.error.S3Error`; if `exc.code == "NoSuchKey"` return 404 `file_not_found`; otherwise re-raise. Already imported in `studies.py`.
- **Test structure:** `services/gateway/tests/test_studies.py` — fixtures `mock_conn`, `mock_minio`, `app` with `dependency_overrides`, helpers `_make_token()`, `_make_minio_stream_response()`, `_study_row()`.

### Institutional Learnings

- Routes must be registered eagerly in `create_app()`, not inside `lifespan` — `httpx.ASGITransport` does not fire ASGI lifespan events so lifespan-registered routes are unreachable in tests. The existing studies router already follows this; no change needed.
- Fire-and-forget audit event emission must never block the response path, must catch all exceptions without re-raising, and must be a no-op when `audit_log_url` is absent/empty.

## Key Technical Decisions

- **Stream raw ZIP bytes, not `stream_zip`:** The `anonymised` endpoint enumerates individual `.dcm` files and re-zips them on the fly via `stream_zip`. `restore.zip` is already a complete ZIP — passing it through `stream_zip` would corrupt it (ZIP-in-ZIP). Use `_minio_chunks_generator` directly as the `StreamingResponse` body.
- **Audit-only background task:** `restored` is the terminal state; there is no successor status to transition to. The background task only posts the `study.restored_downloaded` audit event — it does not run any `UPDATE studies`.
- **Strict status check:** Return 404 (not 409) when status is not `restored` — consistent with R3/R4 and the upstream decision in the requirements doc.

## Open Questions

### Deferred to Implementation

- Exact `_record_restore_download_audit` function name — implementer may choose a name consistent with the file's existing naming convention.

## Implementation Units

- [ ] **Unit 1: Add `download_restored` endpoint and audit background task**

**Goal:** Implement `GET /studies/{alias_id}/restored` in the Gateway studies router, including org-scoped ownership check, status guard, MinIO streaming, `S3Error` handling, and a fire-and-forget audit event.

**Requirements:** R1–R8

**Dependencies:** None — all scaffolding (router, deps, `_minio_chunks_generator`, `_err`, `S3Error` import) already exists.

**Files:**
- Modify: `services/gateway/app/routers/studies.py`
- Test: `services/gateway/tests/test_studies.py`

**Approach:**
- Add a new `async def _record_restore_download_audit(...)` background task function (audit POST only, no DB UPDATE). Mirror the second `try/except` block of `_mark_delivered` — `httpx.AsyncClient(base_url=audit_url, timeout=10.0)`, POST to `/internal/events`, `event_type="study.restored_downloaded"`, swallow all exceptions with `logger.warning`.
- Add `@router.get("/{alias_id}/restored")` handler:
  1. `fetchrow` scoped to `(org_id, alias_id)` — `None` → 404 `study_not_found`.
  2. Check `row["status"] != StudyStatus.restored` → 404 `study_not_found`. (R4 uses 404, not 409, per scope decision.)
  3. Wrap `minio.get_object("processed", f"processed/{org_id}/{alias_id}/restore.zip")` — catch `S3Error` with `exc.code == "NoSuchKey"` → 404 `file_not_found`; re-raise other `S3Error`.
  4. `background_tasks.add_task(_record_restore_download_audit, ...)`.
  5. Return `StreamingResponse(_minio_chunks_generator(minio, "processed", key), media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="study_{alias_id}_restored.zip"', "X-Accel-Buffering": "no"})`.
- Handler signature follows the existing pattern: `alias_id: str`, `background_tasks: BackgroundTasks`, `user: dict = Depends(get_current_user)`, `pool: asyncpg.Pool = Depends(db.get_pool)`, `minio: Minio = Depends(minio_client.get_client)`. No `rdb` parameter needed.

**Patterns to follow:**
- `download_anonymised` in `services/gateway/app/routers/studies.py`
- `_mark_delivered` for the background task shape (audit block only)

**Test scenarios:**
- Happy path: `fetchrow` returns `restored` row, `get_object` returns a mock stream → 200, `Content-Type: application/zip`, `Content-Disposition` contains `study_{alias_id}_restored.zip`, body bytes match mock stream content.
- `X-Accel-Buffering: no` header is present on 200 response.
- Study not found: `fetchrow` returns `None` → 404, `error.code == "study_not_found"`.
- Wrong status: `fetchrow` returns a row with status `anonymised` → 404, `error.code == "study_not_found"`.
- Missing file: `fetchrow` returns `restored` row, `get_object` raises `S3Error(code="NoSuchKey")` → 404, `error.code == "file_not_found"`.
- Unauthenticated: no `Authorization` header → 401.
- Audit task fires: on successful 200 response, verify `httpx.AsyncClient.post` was called with `event_type="study.restored_downloaded"`, correct `org_id`, `alias_id`, and `actor`.
- Re-download allowed: calling the endpoint twice on the same `restored` study returns 200 both times (no status mutation to verify against, but confirms idempotency of the read path).

**Verification:**
- `uv run pytest services/gateway -v -k restored` passes with all new test cases green.
- `GET /studies/{alias_id}/restored` on a study in `restored` status returns a valid ZIP stream.
- `GET /studies/{alias_id}/restored` on a study in any other status returns 404.
- A `study.restored_downloaded` audit event row appears in the audit log after a successful download.

## System-Wide Impact

- **Unchanged invariants:** `study_instance_uid` is never returned; org-scoped access control is enforced identically to all other study endpoints.
- **Error propagation:** Non-`NoSuchKey` `S3Error` propagates as HTTP 500 — consistent with the anonymised endpoint.
- **API surface parity:** No other interface needs a matching change; this is an additive endpoint.
- **Integration coverage:** The background audit task fires after the `StreamingResponse` is consumed — tests should verify the task is registered (added to `background_tasks`) rather than asserting it ran synchronously.

## Risks & Dependencies

| Risk | Mitigation |
|------|------------|
| Restore Engine writes the ZIP to a different key than `processed/{org_id}/{alias_id}/restore.zip` | Key is hardcoded identically in `upload_restore` (studies.py:442) and confirmed by existing tests — single source of truth |
| `S3Error` with unexpected code reaches the client as 500 | Re-raise non-`NoSuchKey` errors; FastAPI default exception handler returns 500 — acceptable, same as the anonymised endpoint |
| Audit log service is down at download time | Fire-and-forget with exception swallowing; audit failure never breaks the download response |

## Sources & References

- **Origin document:** [docs/brainstorms/2026-04-07-001-restored-download-endpoint-requirements.md](../brainstorms/2026-04-07-001-restored-download-endpoint-requirements.md)
- Related code: `services/gateway/app/routers/studies.py` — `download_anonymised`, `_mark_delivered`, `_minio_chunks_generator`, `_err`
- Related code: `services/gateway/tests/test_studies.py` — test fixtures and helpers
- Related code: `services/audit_log/app/routers/events.py` — audit event POST contract
