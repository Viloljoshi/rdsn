---
date: 2026-04-14
status: completed
origin: docs/brainstorms/2026-04-14-001-destination-config-and-result-delivery-requirements.md
type: feat
---

# feat: Destination Config Completeness & AI Result Delivery Pipeline

## Problem Frame

Two gaps block the AI routing pipeline from working end-to-end in production:

1. **`DestinationForm.tsx` is broken and incomplete.** It sends the wrong protocol enum value (`"c_store"` instead of `"cstore"`), the wrong field name (`is_active` instead of `enabled`), and credentials as a nested object instead of a plain string. It shows no C-STORE–specific fields (`ae_title`, `host`, `port`, `tls_required`) or result-configuration fields (`return_method`, `expected_result_format`, `result_timeout_hours`, `webhook_secret`). The gateway API already accepts all of these — the frontend just doesn't send them.

2. **No vendor result inbound path exists.** When an AI vendor finishes processing a study and C-STOREs result DICOMs (SR, GSPS, SEG) back to our SCP, the SCP has no logic to recognise them as results. They'd be re-queued as anonymous patient studies and corrupted. There is also no result re-identification and hospital PACS delivery pipeline.

(see origin: docs/brainstorms/2026-04-14-001-destination-config-and-result-delivery-requirements.md)

---

## Scope Boundaries

- **In scope**: DestinationForm rebuild, SCP result detection, result re-identification, C-STORE delivery to hospital PACS, routing rule result config, dashboard AI Results section, audit events.
- **Out of scope**: DICOMweb STOW-RS inbound results, vendor polling, HL7/FHIR delivery, parsing SR content for display, multi-vendor result aggregation. (see origin)

---

## Research Findings

**Gateway API is complete.** `services/gateway/app/routers/destinations.py` already handles all destination fields including `ae_title`, `host`, `port`, `tls_required`, `return_method`, `expected_result_format`, `result_timeout_hours`, `webhook_secret` (encrypted). Protocol enum is `"cstore"`, not `"c_store"`. The field name for active status is `enabled`, not `is_active`. Credentials is a plain `str`, not a dict. The frontend just doesn't match.

**SCP source AE fields already stored.** `studies.source_ae_title`, `studies.source_host`, `studies.source_port` exist in the schema (confirmed in `infra/postgres/ledger/init/01_schema.sql`). No new columns needed.

**SOP Class UID is accessible before MinIO write.** `event.dataset.SOPClassUID` is readable in `handle_store()` in `services/dicom_scp/dicom_scp/handler.py` at line 92 (after `event.dataset.StudyInstanceUID` is accessed, same pattern). Result detection can branch before the MinIO write.

**`send_cstore()` is reusable.** `services/forward_engine/forward_engine/egress.py` has a `send_cstore(files: list[bytes], ae_title: str, host: str, port: int)` function that can be imported by the result engine for PACS delivery without duplication.

**`study_instance_uid` index is insufficient.** The current index is `UNIQUE(org_id, study_instance_uid)`. The result lookup needs a standalone index on `study_instance_uid` alone (no org filter) since the result SOP arrives without org context.

**No `RESULT_INGEST_JOBS` queue yet.** Needs to be added to `packages/shared/shared/queue_names.py`.

**Result engine currently HTTP-only.** `services/result_engine/result_engine/main.py` consumes `REIDENTIFY_JOBS` and handles re-identification, but is fed only via `POST /results/{alias_id}`. A new consumer loop or queue branch for `RESULT_INGEST_JOBS` is needed.

**DestinationForm bugs confirmed:**
- `Protocol` type uses `"c_store"` — API expects `"cstore"` (fails on create/update)
- Submit sends `is_active` — API field is `enabled` (field silently ignored)
- `buildCredentials()` returns `{ api_key: "..." }` — API expects plain string `"..."` (stored incorrectly)
- Missing: `ae_title`, `host`, `port`, `tls_required`, `return_method`, `expected_result_format`, `result_timeout_hours`, `webhook_secret`
- C-STORE destinations always fail because `ae_title`/`host`/`port` are never captured

---

## High-Level Technical Design

*Directional guidance — not implementation specification.*

```
                DICOM SCP handle_store()
                        │
               inspect SOPClassUID
                  /           \
          is AI result?      patient study
                │                │
     lookup by StudyInstanceUID  → existing anon_jobs path
                │
         match found?
          /         \
    store to MinIO   → accept C-STORE, log result_unmatched
    (anonymised/org/alias_id/results/)
    update study status → ai_result_received
    enqueue RESULT_INGEST_JOBS
                │
         [result_engine RESULT_INGEST_JOBS worker]
                │
         load result SOPs from MinIO
         fetch PHI from Secure Ledger by alias_id
         re-inject PHI into DICOM tags
                │
         check routing_rule.result_return_enabled
          /                   \
    deliver to PACS          store to processed/ only
    (source AE or override)  study → ai_result_available
    send_cstore()
    study → ai_result_delivered / ai_result_failed
```

---

## Implementation Units

### Unit 1 — Database & Queue Constants

**Goal**: Add the standalone `study_instance_uid` index, new result study statuses to the enum, `result_return_enabled` and `result_return_ae_override` columns to `routing_rules`, and `RESULT_INGEST_JOBS` queue constant.

**Requirements**: R6, R7, R12, R13, R14, R15 (see origin)

**Dependencies**: None — pure schema and constants.

**Files**:
- `infra/postgres/ledger/migrations/006_result_delivery.sql` (new)
- `infra/postgres/ledger/init/01_schema.sql` (update inline for fresh installs)
- `packages/shared/shared/study_status.py` (add new statuses)
- `packages/shared/shared/queue_names.py` (add `RESULT_INGEST_JOBS` / `RESULT_INGEST_JOBS_PROCESSING`)

**Approach**:

Migration `006_result_delivery.sql`:
```sql
-- Standalone index for result lookup by Study Instance UID (no org filter needed)
CREATE INDEX IF NOT EXISTS idx_studies_study_instance_uid
    ON studies (study_instance_uid);

-- New result statuses (add to existing enum if using enum type, or just update check constraint)
-- The StudyStatus Python enum drives these; DB stores as TEXT — no enum type change needed.

-- Result return config on routing rules
ALTER TABLE routing_rules
    ADD COLUMN IF NOT EXISTS result_return_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    ADD COLUMN IF NOT EXISTS result_return_ae_override JSONB;
-- result_return_ae_override shape: {"ae_title": "...", "host": "...", "port": 11112}
-- NULL = use source AE; non-null = use override endpoint
```

`study_status.py`: add `AI_RESULT_RECEIVED = "ai_result_received"`, `AI_RESULT_AVAILABLE = "ai_result_available"`, `AI_RESULT_DELIVERED = "ai_result_delivered"`, `AI_RESULT_FAILED = "ai_result_failed"` to the `StudyStatus` enum.

`queue_names.py`: add `RESULT_INGEST_JOBS = "result_ingest_jobs"` and `RESULT_INGEST_JOBS_PROCESSING = "result_ingest_jobs_processing"`.

**Apply migration to live volume**: The migration SQL must also be applied manually to the running DB with `docker compose exec db-ledger psql -U ledger_user alias_ledger -f /migration.sql` (or equivalently via `exec psql ...`). The plan marks this as a manual step for the implementer to perform after writing the SQL file.

**Test file**: `packages/tests/test_study_status.py`

**Test scenarios**:
- New status values appear in the `StudyStatus` enum
- `RESULT_INGEST_JOBS` and `RESULT_INGEST_JOBS_PROCESSING` are distinct strings with no typos
- Migration SQL is idempotent (`IF NOT EXISTS` / `IF NOT EXISTS` on column additions)

**Verification**: `uv run pytest packages/ -v` passes; migration SQL runs twice without error.

---

### Unit 2 — DestinationForm Rebuild

**Goal**: Fix all broken field mappings and add all missing protocol-specific and result-config fields. After this unit, an admin can create a working C-STORE destination with AE title, host, port, and TLS toggle, and configure result return settings for any destination.

**Requirements**: R1, R2, R3, R4, R5 (see origin)

**Dependencies**: None (frontend-only; gateway API already accepts all fields).

**Files**:
- `services/dashboard/src/components/DestinationForm.tsx` (rewrite)
- `services/dashboard/src/app/(protected)/ai-routing/destinations/page.tsx` (update `Destination` interface and table row display)

**Approach**:

Fix `DestinationForm.tsx`:

1. **Fix protocol enum**: Change `Protocol` type to `'dicomweb' | 'rest' | 'cstore'` (remove `'c_store'`). Update the `<option value>` for C-STORE to `"cstore"`.

2. **Fix field names in `DestinationPayload`**: Replace `is_active: boolean` → `enabled: boolean`. Remove `auth_credentials: Record<string, string> | null`. Add `credentials: string | null`.

3. **Fix `buildCredentials()`**: Remove the nested object — the form now has a single text input for the credential value and passes it as a plain string.

4. **Add conditional C-STORE fields** (shown only when `protocol === 'cstore'`):
   - `ae_title` — text input, max 16 chars, required for cstore, validated no spaces
   - `host` — text input, required for cstore (IP or FQDN)
   - `port` — number input, 1–65535, required for cstore, default 11112
   - `tls_required` — toggle, default true (shown for all protocols, but especially meaningful for cstore)

5. **Conditionally hide endpoint URL and auth fields** for `cstore` protocol (not applicable; AE title/host/port replace them).

6. **Add result config section** (shown for all protocols, under a "Result Configuration" heading):
   - `return_method` — select: `none | dicom_cstore | webhook | poll`
   - `expected_result_format` — select: `auto | dicom_sr | dicom_gsps | dicom_seg | json`, default `auto`
   - `result_timeout_hours` — number input, default 24

7. **Add `webhook_secret` field**: Shown only when `return_method === 'webhook'`. Password input. On edit, shows placeholder "REDACTED (leave blank to keep)" when the API returns "**REDACTED**".

8. **Fix submit payload**: Send `enabled` (not `is_active`). Send `credentials` as a string (not nested object). Include all new fields. Include `ae_title`, `host`, `port` when protocol is `cstore`.

9. **Form validation (client-side, displayed as inline error)**:
   - AE title: 1–16 chars, no spaces (cstore only)
   - Host: required for cstore, non-empty
   - Port: 1–65535 for cstore
   - `endpoint_url`: required for dicomweb/rest, must start with https://
   - Surface API 422 errors in the existing error div

Fix `destinations/page.tsx`:

1. Update `Destination` interface to include `ae_title: string | null`, `host: string | null`, `port: number | null`, `enabled: boolean` (replacing `is_active`), and result config fields.

2. Update the table's "Endpoint" column (R4): for `cstore` protocol, display `AE: {ae_title} @ {host}:{port}` instead of `endpoint_url`. For other protocols, show truncated `endpoint_url` as before.

3. Fix status cell: use `dest.enabled` instead of `dest.is_active`.

4. Pass all new fields through the `initial` prop to `DestinationForm` for edit mode.

**Patterns to follow**: `services/dashboard/src/components/RuleBuilder.tsx` — conditional field visibility, inline error display, toggle button pattern.

**Test file**: `services/dashboard/src/components/__tests__/DestinationForm.test.tsx`

**Test scenarios**:
- Renders name, protocol, and active toggle on initial load
- Selecting `cstore` shows ae_title, host, port; hides endpoint_url and auth fields
- Selecting `dicomweb` or `rest` shows endpoint_url and auth fields; hides cstore fields
- Result config fields appear for all protocols
- `webhook_secret` field appears only when `return_method === 'webhook'`
- Submit for `cstore` sends `{ protocol: "cstore", ae_title, host, port, enabled }` (no `is_active`, no `endpoint_url`)
- Submit for `rest` sends `{ protocol: "rest", endpoint_url, credentials: "plain-string", enabled }`
- Client-side validation: AE title with space is rejected; AE title over 16 chars is rejected; port 0 and port 65536 are rejected
- API 422 error is displayed in the error div
- Editing a cstore destination pre-populates ae_title, host, port
- Webhook secret shows REDACTED placeholder on edit when API returns `"**REDACTED**"`

**Verification**: `cd services/dashboard && npm test` passes; dev server at localhost:3001 — create a C-STORE destination and confirm it persists with ae_title/host/port visible in the table row.

---

### Unit 3 — DICOM SCP Result Detection

**Goal**: When the SCP receives a DICOM object with an AI result SOP class (SR, GSPS, SEG), it branches into the result ingest path: looks up `alias_id` by `study_instance_uid`, stores the result SOP in `anonymised/{org}/{alias_id}/results/{sop_uid}.dcm`, updates study status, and enqueues to `RESULT_INGEST_JOBS`. Unmatched results are accepted but logged. Unknown sender AE titles are flagged in the audit log.

**Requirements**: R6, R7, R8, R9, R10 (see origin)

**Dependencies**: Unit 1 (needs `RESULT_INGEST_JOBS` queue constant; needs `study_instance_uid` index for fast lookup; needs `AI_RESULT_RECEIVED` status).

**Files**:
- `services/dicom_scp/dicom_scp/handler.py` (add result detection branch in `handle_store`)
- `services/dicom_scp/tests/test_handler.py` (add result detection tests)

**Approach**:

**SOP class detection**: Define a module-level set of result SOP class UID prefixes and exact UIDs:

```python
# AI result SOP classes (PS3.6 table)
_AI_RESULT_SOP_CLASSES = frozenset({
    "1.2.840.10008.5.1.4.1.1.11.1",  # GSPS
    "1.2.840.10008.5.1.4.1.1.66.4",  # SEG
})
_AI_RESULT_SR_PREFIX = "1.2.840.10008.5.1.4.1.1.88."  # All SR variants

def _is_ai_result_sop(sop_class_uid: str) -> bool:
    return (
        sop_class_uid in _AI_RESULT_SOP_CLASSES
        or sop_class_uid.startswith(_AI_RESULT_SR_PREFIX)
    )
```

**Branch in `handle_store()`**: After extracting `StudyInstanceUID` (step 3 in the existing handler), also extract `SOPClassUID`. If `_is_ai_result_sop(sop_class_uid)` is True, call `_handle_result_store(...)` instead of continuing the normal patient study path.

**`_handle_result_store(event, raw_bytes, study_uid, sop_class_uid, sop_uid, db_factory, minio_client, redis_client, settings, logger)`**:

1. **Lookup by `study_instance_uid`** (no org filter — the vendor doesn't know our org):
   ```sql
   SELECT id, alias_id, org_id, source_ae_title, source_host, source_port
   FROM studies
   WHERE study_instance_uid = $1
   LIMIT 1
   ```
   If no row: audit log `result_unmatched`; return `STATUS_SUCCESS` (accept the C-STORE but don't store).

2. **Audit log `unknown_vendor`** if the sending AE title (`event.assoc.requestor.ae_title`) is not in `ai_destinations.ae_title` for the matched org. This is a soft check — still proceed with storage. (Query `ai_destinations` for matching ae_title.)

3. **Store in MinIO**: `anonymised/{org_id}/{alias_id}/results/{sop_uid}.dcm` using `minio_client.put_object(...)`. **Preserve private tags** — store `raw_bytes` as-is without passing through pydicom anonymisation (R10).

4. **Update study status** to `ai_result_received` in `studies` table.

5. **Enqueue** to `RESULT_INGEST_JOBS`:
   ```json
   {
     "study_id": ...,
     "alias_id": "...",
     "org_id": "...",
     "sop_uid": "...",
     "sop_class_uid": "...",
     "minio_key": "anonymised/{org_id}/{alias_id}/results/{sop_uid}.dcm"
   }
   ```

6. **Return `STATUS_SUCCESS`** — always accept the C-STORE regardless of lookup result (vendors must not receive C-STORE failures for our pipeline issues).

**Thread safety**: `_handle_result_store` uses the same `db_factory()` pattern as `handle_store` — one new psycopg2 connection per call, closed in finally block.

**Patterns to follow**: `services/dicom_scp/dicom_scp/handler.py` lines 66–251 — existing `handle_store` structure, `db_factory()` usage, MinIO put_object pattern, Redis LPUSH for job enqueue.

**Test file**: `services/dicom_scp/tests/test_handler.py`

**Test scenarios**:
- `_is_ai_result_sop` returns True for all SR UIDs under the `1.2.840.10008.5.1.4.1.1.88.*` prefix
- `_is_ai_result_sop` returns True for GSPS (`...11.1`) and SEG (`...66.4`)
- `_is_ai_result_sop` returns False for CT (`1.2.840.10008.5.1.4.1.1.2`) and MR SOP classes
- When an SR SOP class arrives and `study_instance_uid` is found in DB: MinIO key is `anonymised/{org}/{alias_id}/results/{sop_uid}.dcm`, study status updated to `ai_result_received`, job enqueued to `RESULT_INGEST_JOBS`
- When `study_instance_uid` is not found: `STATUS_SUCCESS` returned, no MinIO write, audit log called with `result_unmatched`
- When sending AE title not in `ai_destinations`: audit log called with `unknown_vendor` but storage proceeds
- Patient SOP classes (CT, MR, etc.) are NOT affected — they continue through the normal anon_jobs path
- Raw bytes stored to MinIO as-is (no anonymisation, no private tag removal)

**Verification**: `uv run pytest services/dicom_scp -v` passes.

---

### Unit 4 — Result Engine: Re-identification & PACS Delivery

**Goal**: The result engine consumes `RESULT_INGEST_JOBS`, re-identifies result DICOMs by injecting PHI, and C-STOREs them to the hospital PACS — either the study's source AE or the routing rule's override AE. Status transitions and audit events are emitted throughout.

**Requirements**: R11, R12, R13, R14, R15, R18 (see origin)

**Dependencies**: Unit 1 (queue constant, new statuses). Unit 3 (enqueues to the queue).

**Files**:
- `services/result_engine/result_engine/main.py` (add `RESULT_INGEST_JOBS` consumer loop)
- `services/result_engine/result_engine/reidentify.py` (add or extend result re-identification function)
- `services/result_engine/result_engine/deliver.py` (new: C-STORE delivery wrapper)
- `services/result_engine/tests/test_result_reidentify.py` (new)
- `services/result_engine/tests/test_result_deliver.py` (new)

**Approach**:

**`main.py` — add second consumer loop**: The result engine's `main()` currently runs a BLMOVE loop on `REIDENTIFY_JOBS`. Add a parallel BLMOVE loop on `RESULT_INGEST_JOBS` / `RESULT_INGEST_JOBS_PROCESSING`. Run both loops in separate threads (matching the existing worker pattern). Each loop calls `process_result_ingest_job(job, ...)`.

**`reidentify.py` — `reidentify_result(alias_id, sop_bytes, secure_ledger_url) -> bytes`**:
1. Fetch PHI from Secure Ledger: `GET {secure_ledger_url}/phi/{alias_id}` → dict with `PatientName`, `PatientID`, `StudyDate`, `AccessionNumber`, `StudyInstanceUID`.
2. Parse SOP bytes with pydicom (`dcm = pydicom.dcmread(io.BytesIO(sop_bytes))`).
3. Re-inject PHI tags: `dcm.PatientName`, `dcm.PatientID`, `dcm.StudyDate`, `dcm.AccessionNumber`, `dcm.StudyInstanceUID`. **Do not strip private tags** (R10 — they carry vendor AI metadata).
4. Re-serialize to bytes: `io.BytesIO(); dcm.save_as(buf, write_like_original=False)`.
5. Return re-identified bytes.

**`deliver.py` — `deliver_to_pacs(files: list[bytes], ae_title: str, host: str, port: int) -> None`**:
- Import `send_cstore` from `forward_engine.egress` OR duplicate the pynetdicom SCU call locally (prefer import if the forward_engine package is accessible; otherwise inline — check imports at implementation time).
- Raises on failure so the caller can mark study as `ai_result_failed`.

**`process_result_ingest_job(job, db_factory, minio_client, redis_client, settings)`**:
1. Load result SOP bytes from MinIO: `minio_client.get_object(bucket, job["minio_key"])`.
2. Re-identify: call `reidentify_result(alias_id, sop_bytes, settings.secure_ledger_url)`.
3. Store re-identified bytes to `processed/{org_id}/{alias_id}/results/{sop_uid}.dcm` (for download if needed).
4. Determine delivery target:
   ```sql
   SELECT rr.result_return_enabled, rr.result_return_ae_override,
          s.source_ae_title, s.source_host, s.source_port
   FROM routing_rules rr
   JOIN studies s ON s.id = $1
   WHERE rr.id = (
     -- find the matched routing rule for this study (stored in ai_routing_jobs or studies)
   )
   ```
   **Note**: If the matched routing rule ID is not stored on the study, fall back to delivering to `source_ae_title`/`source_host`/`source_port` from the `studies` row. This is acceptable for MVP — the routing rule override is best-effort.
5. If `result_return_enabled = false`: update status to `ai_result_available`, emit `ai_result_reidentified` audit event. Done.
6. If `result_return_enabled = true`: call `deliver_to_pacs(files, ae_title, host, port)` — use `result_return_ae_override` if set, else `source_ae_title`/`source_host`/`source_port`.
7. On delivery success: update status to `ai_result_delivered`, emit `ai_result_delivered` audit event.
8. On delivery failure after retries: update status to `ai_result_failed`, emit `ai_result_failed` audit event.

**Retry**: Follow existing worker pattern — if `deliver_to_pacs` raises, catch the exception, log it, and re-LPUSH the job back for retry. Retry count tracked in the job dict. After 3 retries, mark `ai_result_failed`.

**Patterns to follow**: `services/restore_engine/restore_engine/main.py` — BLMOVE loop, db_factory usage, status update pattern. `services/forward_engine/forward_engine/egress.py` — `send_cstore()`.

**Test file**: `services/result_engine/tests/test_result_reidentify.py`, `services/result_engine/tests/test_result_deliver.py`

**Test scenarios for `reidentify_result`**:
- PHI tags (PatientName, PatientID, StudyDate, AccessionNumber, StudyInstanceUID) are re-injected from Secure Ledger response
- Private tags in the original SOP bytes are preserved in the output bytes
- AI-specific SR/GSPS content (non-PHI tags) is unchanged in the output
- If Secure Ledger returns 404, a specific exception is raised (not silently swallowed)

**Test scenarios for `process_result_ingest_job`**:
- Happy path: SOP loaded from MinIO, re-identified, delivered to `source_ae_title`/`source_host`/`source_port`, study status updated to `ai_result_delivered`
- `result_return_enabled = false`: study status set to `ai_result_available`, no C-STORE attempted
- `result_return_ae_override` set: delivery uses override AE, not source AE
- C-STORE delivery failure: status set to `ai_result_failed`, `ai_result_failed` audit event emitted
- Job with `retry_count = 3`: marked failed without further C-STORE attempt

**Verification**: `uv run pytest services/result_engine -v` passes.

---

### Unit 5 — Routing Rule Result Configuration

**Goal**: Expose `result_return_enabled` and `result_return_ae_override` on routing rules via gateway API and the `RuleBuilder` form. The rules list shows a `→ PACS` badge on rules with result return enabled.

**Requirements**: R13, R14, R16, R17 (see origin)

**Dependencies**: Unit 1 (columns exist on `routing_rules`).

**Files**:
- `services/gateway/app/routers/routing_rules.py` (add fields to Pydantic models and response serialization)
- `services/dashboard/src/components/RuleBuilder.tsx` (add result config section)
- `services/dashboard/src/app/(protected)/ai-routing/routing-rules/page.tsx` (update `RoutingRule` interface, add `→ PACS` badge)
- `services/gateway/tests/test_routing_rules.py` (extend)

**Approach**:

**`routing_rules.py`**:
- Add `result_return_enabled: bool = True` to `RuleCreate` and `RulePatch` models.
- Add `result_return_ae_override: dict | None = None` to both (JSONB — shape: `{"ae_title": "...", "host": "...", "port": 11112}`).
- Validate `result_return_ae_override` when present: `ae_title` 1–16 chars no spaces, `host` non-empty and passes `_is_ssrf_host()` check, `port` 1–65535.
- Include `result_return_enabled` and `result_return_ae_override` in all SELECT and RETURNING clauses.
- Include both in `_rule_to_dict()` response serialization.

**`RuleBuilder.tsx`**:
- Add `result_return_enabled: boolean` (default `true`) and `result_return_ae_override: { ae_title: string; host: string; port: number } | null` to `RulePayload`.
- Add a "Result Return" section below the Assurance Gate section:
  - Toggle: `result_return_enabled` — label "Return results to PACS" — on by default.
  - When toggle is on: collapsible "Customise result destination" section (collapsed by default, with a `<details>` or expand button):
    - AE Title input (1–16 chars, no spaces)
    - Host input
    - Port number input (default 11112)
  - When toggle is off: show informational text "Re-identified results will be stored in MinIO for admin download."

**`routing-rules/page.tsx`**:
- Update `RoutingRule` interface: add `result_return_enabled: boolean`, `result_return_ae_override: { ae_title: string; host: string; port: number } | null`.
- In the rules table's Name column (or add a new badge column): show `→ PACS` badge (emerald) when `result_return_enabled = true`, "results off" badge (slate) when false.
- Pass `result_return_enabled` and `result_return_ae_override` through the `initial` prop to `RuleBuilder` on edit.

**Patterns to follow**: Existing assurance_enabled toggle in `RuleBuilder.tsx` and `ShieldCheck` badge in the rules list.

**Test file**: `services/gateway/tests/test_routing_rules.py`

**Test scenarios (gateway)**:
- `POST /routing-rules` with `result_return_enabled: false` persists and returns `false`
- `POST /routing-rules` with `result_return_ae_override: {ae_title, host, port}` persists and is returned in response
- `PATCH /routing-rules/{id}` can toggle `result_return_enabled` on/off
- `result_return_ae_override` with private `host` is rejected 422
- `result_return_ae_override` with AE title > 16 chars is rejected 422
- `result_return_ae_override` with port 0 or port 65536 is rejected 422
- `result_return_ae_override: null` clears the override

**Test scenarios (dashboard — RuleBuilder)**:
- Result Return toggle appears and defaults to on
- Toggling off hides the customise section and shows informational text
- Toggling on shows the customise section expander
- Expanding shows ae_title, host, port fields
- Submit includes `result_return_enabled` and `result_return_ae_override` in payload

**Verification**: `uv run pytest services/gateway -v` passes; `cd services/dashboard && npm test` passes.

---

### Unit 6 — Audit Log Events & Dashboard AI Results Section

**Goal**: New audit event types appear in the audit log. The study detail page shows an "AI Results" section when the study is in a result-related status, including result type badges, delivery status, and download button.

**Requirements**: R18, R19, R20 (see origin)

**Dependencies**: Units 3 and 4 (emit the new audit events).

**Files**:
- `services/audit_log/audit_log/models.py` or equivalent (add new event types to enum/set)
- `services/dashboard/src/app/(protected)/studies/[aliasId]/page.tsx` (add AI Results section)
- `services/dashboard/src/app/(protected)/audit-log/page.tsx` (add `ai_result_received` filter chip)

**Approach**:

**Audit log event types**: Add to the valid event type set:
- `ai_result_received`
- `result_unmatched`
- `ai_result_reidentified`
- `ai_result_delivered`
- `ai_result_failed`

Check `services/audit_log/` for where event types are validated or stored.

**Study detail page `[aliasId]/page.tsx`**:
- Add "AI Results" section shown when `study.status` is in `["ai_result_received", "ai_result_available", "ai_result_delivered", "ai_result_failed"]`.
- Display result type badges: SR, GSPS, SEG — derived by listing files under `anonymised/{org}/{alias_id}/results/` in MinIO or by adding a `result_types` column/field to the study record. **Simpler approach**: add a `result_sop_classes` JSONB column to `studies` or use a gateway endpoint `GET /studies/{alias_id}/results` that lists MinIO objects. Choose the gateway endpoint approach to avoid another migration — implement a lightweight `GET /studies/{alias_id}/results` that lists MinIO keys and returns SOP class UIDs from job records.
- Delivery status section:
  - `ai_result_received`: "Received — pending re-identification"
  - `ai_result_available`: "Available — results stored, not delivered to PACS" + Download ZIP button
  - `ai_result_delivered`: "Delivered to PACS"
  - `ai_result_failed`: "Delivery failed — {error detail from audit log}"
- Download button (when `ai_result_available`): calls `GET /studies/{alias_id}/results/download` → returns ZIP of re-identified result DICOMs. Gateway streams the ZIP from MinIO `processed/` bucket.

**Audit log filter chip (R19)**:
- Add `ai_result_received` as a filter chip alongside `assurance_blocked` and `forwarding_failed` in the audit log UI.

**Patterns to follow**: Existing study detail page structure; existing audit log filter chips; existing download button in the restore flow.

**Test scenarios**:
- Study with status `ai_result_delivered` shows "AI Results" section with "Delivered to PACS" text
- Study with status `ai_result_available` shows Download button
- Study with status other than result statuses shows no "AI Results" section
- Audit log shows `ai_result_received` filter chip
- Clicking `ai_result_received` chip filters log to matching events

**Verification**: Manual verification on dev server — create a mock result status in the DB and confirm the study detail page renders correctly; confirm audit log chip filters correctly.

---

## Dependencies Between Units

```
Unit 1 (DB + constants)
    └─▶ Unit 3 (SCP result detection) — needs queue constant + index + new statuses
    └─▶ Unit 4 (result engine)        — needs queue constant + new statuses
    └─▶ Unit 5 (routing rule config)  — needs new columns on routing_rules

Unit 3 ─▶ Unit 4 (SCP enqueues to RESULT_INGEST_JOBS; engine consumes it)

Units 3+4 ─▶ Unit 6 (audit events emitted in 3+4; dashboard reads status set in 4)

Unit 2 (DestinationForm) — independent, can run in parallel with Units 1–4
Unit 5 (rule result config) — depends on Unit 1 only
Unit 6 (dashboard) — depends on 3+4 only for audit events; study detail can be stubbed earlier
```

**Recommended order**: Unit 1 → (Unit 2 in parallel) → Unit 3 → Unit 4 → Unit 5 → Unit 6.

---

## Requirements Trace

| Requirement | Unit |
|---|---|
| R1 — protocol-specific fields in DestinationForm | Unit 2 |
| R2 — result config fields in DestinationForm | Unit 2 |
| R3 — webhook_secret field with REDACTED masking | Unit 2 |
| R4 — connection info summary in destinations list | Unit 2 |
| R5 — client-side validation + surface API errors | Unit 2 |
| R6 — SCP accepts inbound from vendor AE titles; unknown AE audit | Unit 3 |
| R7 — SCP detects AI result SOP classes, looks up alias_id by Study UID | Unit 3 |
| R8 — store results in MinIO, update status, enqueue | Unit 3 |
| R9 — unmatched result accepted, logged | Unit 3 |
| R10 — private tags preserved in stored result files | Unit 3 |
| R11 — result_engine loads SOPs, fetches PHI, re-injects | Unit 4 |
| R12 — default delivery to source AE | Unit 4 |
| R13 — per-rule result_return_ae_override | Units 4 + 5 |
| R14 — result_return_enabled = false → MinIO only | Units 4 + 5 |
| R15 — status transitions + ai_result_failed audit | Unit 4 |
| R16 — RuleBuilder exposes result return config | Unit 5 |
| R17 — routing rules list shows → PACS / results off badge | Unit 5 |
| R18 — new audit event types | Units 3 + 4 + 6 |
| R19 — ai_result_received audit filter chip | Unit 6 |
| R20 — study detail AI Results section | Unit 6 |

---

## Deferred to Implementation

- **[Affects R13] Matching routing rule ID on studies**: The result engine needs to find which routing rule was matched for a study to check `result_return_enabled`/`result_return_ae_override`. Check whether `ai_routing_jobs` or `studies` stores the matched rule ID. If not, fall back to using `source_ae_title`/`source_host`/`source_port` from the studies row for MVP delivery — the override path will only work when the rule ID is discoverable. Add a `matched_rule_id` column to `studies` if the FK doesn't exist.

- **[Affects Unit 4] Import path for `send_cstore`**: Check if `forward_engine` is accessible as a Python package from `result_engine`'s uv workspace configuration. If yes, `from forward_engine.egress import send_cstore`. If not, inline the minimal pynetdicom SCU call in `deliver.py` — it is ~30 lines.

- **[Affects Unit 6] `GET /studies/{alias_id}/results` gateway endpoint**: Implementation should check whether `result_sop_classes` is best stored as a JSONB column on `studies` (added in migration 007) or derived by listing MinIO object keys. Listing MinIO is simpler but slightly slower; a JSONB column avoids the extra I/O. Decide at implementation time based on whether other callers need the list.

---

## Migration Checklist (Live Volume)

After writing migration SQL, run against the live DB:

```bash
docker compose exec db-ledger psql -U ledger_user alias_ledger << 'EOF'
\i /path/to/006_result_delivery.sql
EOF
```

Or inline:
```bash
docker compose exec db-ledger psql -U ledger_user alias_ledger -c "
  CREATE INDEX IF NOT EXISTS idx_studies_study_instance_uid ON studies (study_instance_uid);
  ALTER TABLE routing_rules
    ADD COLUMN IF NOT EXISTS result_return_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    ADD COLUMN IF NOT EXISTS result_return_ae_override JSONB;
"
```

---

## Success Criteria (from origin)

- Creating a C-STORE destination requires AE title, host, and port — the form validates them and the forward engine can open a DICOM association with the stored values.
- When a vendor AI C-STOREs an SR object back to our SCP using the original Study Instance UID, the SCP stores it, the result engine re-identifies it, and it arrives at the hospital PACS AE within 60 seconds of the vendor completing delivery.
- A routing rule with `result_return_enabled = false` keeps re-identified results in MinIO and never C-STOREs them — no regression on the existing deliver path.
- All inbound result events appear in the audit log with alias_id, SOP class, and matched routing rule name.
