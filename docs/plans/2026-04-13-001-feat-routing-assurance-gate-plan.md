---
title: "feat: Routing Assurance Gate — per-rule PHI validation before AI forwarding"
type: feat
status: completed
date: 2026-04-13
origin: docs/brainstorms/2026-04-13-002-routing-assurance-gate-requirements.md
---

# feat: Routing Assurance Gate — per-rule PHI validation before AI forwarding

## Overview

Adds an optional PHI validation gate to each routing rule. When `assurance_enabled = true`, the forward engine loads each anonymised SOP instance from MinIO and checks it against the DICOM PS3.15 Basic Confidentiality Profile **before** transmitting to the AI destination. Studies with residual non-empty PHI are blocked (status → `blocked`) with a structured audit event and optional webhook alert. Studies where PS3.15 tags are absent or contain only empty/zero-length values pass through unchanged.

## Problem Frame

The forward engine currently trusts the anon engine's PS3.15 post-anonymisation check implicitly. For higher-assurance deployments — or for routing rules that target vendors not fully trusted — operators need an independent, per-rule gate that can prove (and record) that no PHI left the platform. (See origin: `docs/brainstorms/2026-04-13-002-routing-assurance-gate-requirements.md`)

## Requirements Trace

- R1. Routing rule has `assurance_enabled` boolean (default: false)
- R2. Routing rule has optional `assurance_alert_webhook` URL
- R3. Dashboard routing rule form exposes assurance toggle and webhook URL field
- R4–R8. Forward engine validates every SOP instance; 3-tier check (absent / empty / non-empty); dummy-value compliant; `stop_before_pixels=True`; private tags = warning not block
- R9–R11. Block entire study on any violation; status → `blocked`; no instances forwarded
- R12. Blocked studies visible in dashboard with violation detail; re-trigger available
- R13–R14. Audit events `assurance_passed` / `assurance_blocked`; queryable in audit log UI
- R15–R16. Study detail assurance badge; shield icon on rules with assurance active

## Scope Boundaries

- Pixel-burned PHI detection is out of scope (existing modality flag-and-hold handles that)
- Re-anonymisation is out of scope — the gate validates and blocks, it does not remediate
- Per-tag strictness overrides are out of scope — full PS3.15 tag set is always checked
- Studies that did not pass through this platform's anon engine are not covered by this gate

## Context & Research

### Relevant Code and Patterns

- **Forward engine job loop**: `services/forward_engine/forward_engine/main.py` — `_process_forward_job()` runs: load destination → check status → `_download_anonymised_files()` → protocol dispatch. The assurance gate inserts between download and dispatch.
- **Job payload** (anon engine → forward engine): `{org_id, alias_id, destination_id}` — no `rule_id`. Forward engine must query `studies.matched_rule_id` to find the rule, then load assurance config from `routing_rules`.
- **Validation function**: `services/anon_engine/anon_engine/validation.py` — `validate_phi_removed()` does a **binary** presence check (tag exists → violation). Must be enhanced to 3-tier and moved to the shared package.
- **Shared package**: `packages/shared/` — forward engine already imports `shared.study_status`, `shared.queue_names`, `shared.crypto`. A new `shared/validation.py` module is the right destination for the enhanced function.
- **Status transition to `blocked`**: Anon engine transitions `anonymised → blocked`. Forward engine must transition `forwarding → blocked` — same `_update_status()` helper, different `from_status` argument.
- **Audit client**: `services/forward_engine/forward_engine/audit_client.py` — synchronous `httpx.Client` POST to `/internal/events`. Pattern: pass `metadata={"violations": ..., "rule_name": ..., "destination_name": ...}`.
- **Fire-and-forget webhook**: Modelled on `shared/event_publisher.py` — urllib or httpx, 3-5 second timeout, all exceptions swallowed and logged, never blocks the job loop.
- **pydicom config**: `pydicom.config.convert_wrong_length_to_UN = True` must be set before parsing in the new shared validation module to handle vendor-malformed private tags (already set in `anon_engine/anonymise.py` and `forward_engine/egress.py`).
- **DB migration pattern**: `infra/postgres/ledger/migrations/` — next file is `005_assurance_gate.sql`. Init script at `infra/postgres/ledger/init/01_schema.sql` must also be updated.
- **Gateway router pattern**: `services/gateway/app/routers/routing_rules.py` — `RuleCreate` / `RulePatch` Pydantic models, `_row_to_rule()` dict builder, `_add()` dynamic UPDATE helper.
- **Dashboard routing rules page**: `services/dashboard/src/app/(protected)/ai-routing/routing-rules/page.tsx` with `RuleBuilder` component (`@/components/RuleBuilder`).
- **Audit log filter chips**: `services/dashboard/src/app/(protected)/audit/_audit-content.tsx` — `INCIDENT_EVENT_TYPES` tuple and `INCIDENT_LABELS` map.
- **Test pattern for forward engine**: `services/forward_engine/tests/test_main.py` — plain `def` tests, psycopg2 cursor mocked with `MagicMock`, MinIO mocked with objects having `.object_name`/`.read()`, `patch("forward_engine.main.*")` for helpers.

### Institutional Learnings

- `validate_phi_removed()` was already moved once — keep `_PS315_REMOVE_TAGS` in the shared module as the single source of truth to avoid the current manual-sync risk between `anonymise.py` and `validation.py`.
- `publish_study_status()` is fire-and-forget and must never block the pipeline — the assurance alert webhook must follow the same pattern.
- `pydicom.config.convert_wrong_length_to_UN = True` must precede any `dcmread()` call in any new module that uses pydicom.
- asyncpg JSONB: pass `json.dumps(value)` when binding Python dicts/lists; never pass raw Python types directly.

### External References

- DICOM PS3.15 Table E.1 — Action codes: X (remove), Z (zero/replace), D (dummy). Z-action means a tag may remain but must be empty or zero-length — these should not be flagged as violations.

## Key Technical Decisions

- **3-tier validation in shared package**: `validate_phi_removed()` is moved to `packages/shared/shared/validation.py` and enhanced with a `strict: bool = True` parameter. `strict=True` (default) preserves the existing anon engine behavior (any presence = violation). `strict=False` adds the 3-tier logic: only non-empty, non-dummy values are violations; empty/zero-length are compliant warnings. (See origin: R5, R6, Dependencies section)

- **Forward engine queries `matched_rule_id` from DB rather than adding `rule_id` to job payload**: Avoids changing the job payload schema and the anon engine's `_dispatch_after_anonymised()`. The forward engine already queries the DB for destination config — one additional SELECT for `studies.matched_rule_id` is low cost and keeps the payload contract stable. (Resolved from: deferred question in origin doc)

- **Assurance gate runs on every SOP instance**: R4 requires every SOP instance to pass before any are forwarded. `_download_anonymised_files()` already returns `list[bytes]`, so the forward engine can iterate and validate before the protocol dispatch block. (Resolved from: deferred question in origin doc — assume < 500ms for typical 200-SOP study given `stop_before_pixels=True`)

- **`anon_engine/validation.py` keeps its own copy of `_PS315_REMOVE_TAGS` short-term**: During this unit, only `shared/validation.py` is created. Migrating `anon_engine/validation.py` to import from shared is deferred to avoid changing the anon engine in the same diff, reducing blast radius. The comment "source of truth" in `anon_engine/validation.py` should be updated to point to the shared copy.

- **Private tag detection**: `assess_phi_tags()` (strict=False mode) calls `pydicom.Dataset` iteration to collect private tag groups. Returns `private_tag_groups: list[str]` (hex group identifiers). These appear in audit `metadata` as warnings, never in violations — no study is blocked for private tags alone.

- **Blocked study re-trigger deferred to implementation**: R12 requires an admin to be able to re-trigger forwarding. The mechanism (re-enqueue to `forward_jobs` or `anon_jobs`) is an execution-time detail — the plan records it as a deferred question rather than pre-deciding the queue name.

## Open Questions

### Resolved During Planning

- **Where does `rule_id` come from in the forward engine?** — Forward engine looks up `studies.matched_rule_id` from DB using `alias_id`. No job payload change needed.
- **Are empty/zero-length values violations in the assurance gate?** — No. PS3.15 Z-actions are compliant. Only non-empty, non-dummy values are violations (strict=False).
- **Does forward engine need to check every SOP or just the first?** — Every SOP instance (R4). The existing `_download_anonymised_files()` already returns all files.

### Deferred to Implementation

- **Re-trigger mechanism for blocked studies** (affects R12): Which queue does the re-triggered job enter — `forward_jobs` directly (skipping re-anonymisation) or `anon_jobs` (full re-process)? Verify against actual queue handler logic before implementing.
- **VR-specific empty-value patterns** (affects R5, R6): Enumerate all "empty" representations for DICOM VRs DA (`00000000`), TM (`000000.000`), PN (`^^^^^`), LO/SH/CS/LT (`""`), UI (all-zeros UID). Confirm the compliant-value set is complete before implementation.
- **RuleBuilder component shape** (affects Unit 5): Read `services/dashboard/src/components/RuleBuilder.tsx` to understand the existing form field pattern before adding assurance fields. Match naming and layout conventions exactly.

## High-Level Technical Design

> *This illustrates the intended approach and is directional guidance for review, not implementation specification. The implementing agent should treat it as context, not code to reproduce.*

**Forward engine job flow with assurance gate:**

```
_process_forward_job(job)
  ├─ _load_destination(conn, destination_id, org_id, encryption_key)
  ├─ _check_forwarding_status(conn, org_id, alias_id)
  ├─ _download_anonymised_files(minio_client, org_id, alias_id) → list[bytes]
  │
  ├─ [NEW] _load_rule_assurance(conn, org_id, alias_id)
  │         SELECT r.assurance_enabled, r.assurance_alert_webhook
  │         FROM routing_rules r
  │         JOIN studies s ON s.matched_rule_id = r.id
  │         WHERE s.org_id = %s AND s.alias_id = %s
  │
  ├─ [NEW] if assurance_enabled:
  │         violations_by_sop = {}
  │         warnings_by_sop  = {}
  │         for sop_uid, sop_bytes in files:
  │             result = assess_phi_tags(sop_bytes)   # strict=False
  │             if result.violations:
  │                 violations_by_sop[sop_uid] = result.violations
  │             if result.warnings or result.private_tags:
  │                 warnings_by_sop[sop_uid] = {...}
  │
  │         if violations_by_sop:
  │             _update_blocked(conn, org_id, alias_id)          # forwarding → blocked
  │             audit_client.record("assurance_blocked", ...)
  │             _fire_assurance_alert(webhook_url, payload)       # fire-and-forget
  │             redis_client.lrem(FORWARD_JOBS_PROCESSING, ...)
  │             return   ← STOP, do not forward
  │
  │         audit_client.record("assurance_passed", metadata={warnings})
  │
  └─ protocol dispatch (C-STORE / DICOMweb / REST) — unchanged
```

**3-tier validation logic (strict=False):**

```
assess_phi_tags(dcm_bytes, strict=False):
  ds = dcmread(BytesIO(dcm_bytes), stop_before_pixels=True)
  for tag, keyword in _PS315_REMOVE_TAGS:
    if tag not in ds: continue           # absent → clean
    value = str(ds[tag].value).strip()
    if value == "" or is_dummy(value):   # empty/dummy → warning
        warnings.append(keyword)
    else:                                # non-empty → violation
        violations.append(keyword)
  for elem in ds:                        # private tags
    if elem.tag.is_private:
        private_tags.append(hex(elem.tag.group))
  return AssessmentResult(violations, warnings, private_tags)
```

## Implementation Units

- [x] **Unit 1: DB migration — add assurance columns to routing_rules**

  **Goal:** Add `assurance_enabled` and `assurance_alert_webhook` columns to the live table and init schema.

  **Requirements:** R1, R2

  **Dependencies:** None

  **Files:**
  - Create: `infra/postgres/ledger/migrations/005_assurance_gate.sql`
  - Modify: `infra/postgres/ledger/init/01_schema.sql` (add columns to routing_rules CREATE TABLE)

  **Approach:**
  - Migration file: `ALTER TABLE routing_rules ADD COLUMN IF NOT EXISTS assurance_enabled BOOLEAN NOT NULL DEFAULT FALSE; ALTER TABLE routing_rules ADD COLUMN IF NOT EXISTS assurance_alert_webhook TEXT;`
  - Init script: add the same two columns inline to the routing_rules table definition so `make destroy && make up` produces a fully up-to-date schema

  **Patterns to follow:**
  - Existing migration files in `infra/postgres/ledger/migrations/` for naming and SQL style
  - `IF NOT EXISTS` on all DDL for idempotency

  **Test scenarios:**
  - Happy path: apply migration to a DB with existing routing_rules rows — existing rows gain `assurance_enabled = false` and `assurance_alert_webhook = NULL`; no data lost
  - Happy path: fresh `make destroy && make up` — schema matches migrated state exactly

  **Verification:**
  - `SELECT assurance_enabled, assurance_alert_webhook FROM routing_rules LIMIT 1;` succeeds on both upgraded and fresh volumes

---

- [x] **Unit 2: Shared validation module with 3-tier PHI assessment**

  **Goal:** Create `packages/shared/shared/validation.py` with the enhanced `assess_phi_tags()` function that does 3-tier PS3.15 checking (violations / warnings / private_tags) and a `strict` mode for backward compatibility.

  **Requirements:** R4, R5, R6, R7, R8

  **Dependencies:** None (creates a new module)

  **Files:**
  - Create: `packages/shared/shared/validation.py`
  - Modify: `packages/shared/pyproject.toml` (ensure `pydicom` is a dependency if not already)
  - Test: `packages/shared/tests/test_validation.py` (create if not exists, or add to existing)

  **Approach:**
  - Move `_PS315_REMOVE_TAGS` dict (39 tags) from `anon_engine/validation.py` into the new shared module — this becomes the single source of truth
  - Define an `AssessmentResult` dataclass (or namedtuple): `violations: list[str]`, `warnings: list[str]`, `private_tag_groups: list[str]`
  - `assess_phi_tags(dcm_bytes: bytes, strict: bool = True) -> AssessmentResult`:
    - Set `pydicom.config.convert_wrong_length_to_UN = True` before `dcmread` (import-time module-level, matching `egress.py` pattern)
    - `strict=True`: any tag present → violation (preserves existing anon engine behavior)
    - `strict=False`: tag present + non-empty + not a known dummy value → violation; tag present + empty/zero-length or known dummy → warning; private tags → private_tag_groups
    - Known dummy values for `strict=False`: empty string, whitespace-only, `^^^^^` (PN), `00000000` (DA), `000000.000` (TM), all-zero UIDs, `ANONYMOUS`, `UNKNOWN`
  - Update `anon_engine/validation.py`: import `_PS315_REMOVE_TAGS` from `shared.validation` instead of defining it locally; update comment noting shared module is now source of truth. Keep `validate_phi_removed()` function as-is for backward compatibility.
  - Do NOT remove `validate_phi_removed()` from `anon_engine/validation.py` — only change the import of `_PS315_REMOVE_TAGS`

  **Patterns to follow:**
  - `packages/shared/shared/` — existing module structure (study_status.py, crypto.py, etc.)
  - `pydicom.config.convert_wrong_length_to_UN = True` at module level (see `anon_engine/anonymise.py`)

  **Test scenarios:**
  - Happy path `strict=True`: tag absent → not in violations
  - Happy path `strict=True`: tag present with any value → in violations (existing behavior preserved)
  - Happy path `strict=False`: tag absent → not in violations or warnings
  - Happy path `strict=False`: `PatientName` present with `""` → in warnings, not violations
  - Happy path `strict=False`: `PatientName` present with `"^^^^^"` → in warnings, not violations
  - Happy path `strict=False`: `PatientName` present with `"JOHN DOE"` → in violations
  - Happy path `strict=False`: `PatientBirthDate` present with `"00000000"` → in warnings
  - Happy path `strict=False`: `PatientBirthDate` present with `"19820315"` → in violations
  - Edge case: private tag present → in `private_tag_groups`, not in violations
  - Edge case: malformed DICOM bytes → raises `pydicom.errors.InvalidDicomError` (caller handles)
  - Edge case: completely clean file (all PS3.15 tags absent) → empty violations, empty warnings
  - Integration: `validate_phi_removed()` in `anon_engine/validation.py` still works correctly after the `_PS315_REMOVE_TAGS` import is changed to shared

  **Verification:**
  - `uv run pytest packages/shared -v` passes
  - `uv run pytest services/anon_engine -v` passes without modification (backward compat)

---

- [x] **Unit 3: Gateway router — expose assurance fields on routing_rules CRUD**

  **Goal:** Add `assurance_enabled` and `assurance_alert_webhook` to the routing_rules API so the dashboard and external callers can read and write them.

  **Requirements:** R1, R2, R3

  **Dependencies:** Unit 1 (DB columns must exist)

  **Files:**
  - Modify: `services/gateway/app/routers/routing_rules.py`
  - Modify: `services/gateway/tests/test_routing_rules.py` (add tests for new fields)

  **Approach:**
  - Add `assurance_enabled: bool = False` to `RuleCreate`
  - Add `assurance_enabled: bool | None = None` and `assurance_alert_webhook: str | None = None` to `RulePatch`
  - Update `_row_to_rule()` to include `"assurance_enabled": row["assurance_enabled"]` and `"assurance_alert_webhook": row["assurance_alert_webhook"]`
  - Update all SELECT queries (list, get, create, update) to include the two new columns
  - In the UPDATE dynamic builder, add `_add("assurance_enabled", body.assurance_enabled)` and `_add("assurance_alert_webhook", body.assurance_alert_webhook)` when not None
  - In the INSERT (create), include `assurance_enabled` and `assurance_alert_webhook` in the column list and `$N` params

  **Patterns to follow:**
  - Existing `_add()` dynamic UPDATE helper in `routing_rules.py`
  - Existing `RuleCreate` / `RulePatch` pattern for optional fields

  **Test scenarios:**
  - Happy path: `POST /routing-rules` with `assurance_enabled: true` and `assurance_alert_webhook: "https://hooks.example.com/alert"` → rule created, response includes both fields
  - Happy path: `GET /routing-rules` → response includes `assurance_enabled` and `assurance_alert_webhook` on each rule
  - Happy path: `PATCH /routing-rules/{id}` with `{"assurance_enabled": true}` → only that field updates; `assurance_alert_webhook` unchanged
  - Happy path: `POST /routing-rules` without `assurance_enabled` → defaults to `false`
  - Edge case: `PATCH /routing-rules/{id}` with `assurance_alert_webhook: null` → sets webhook to null

  **Verification:**
  - `uv run pytest services/gateway -v` passes

---

- [x] **Unit 4: Forward engine — assurance gate validation and block logic**

  **Goal:** Implement the PHI validation gate inside `_process_forward_job()`. When the matched routing rule has `assurance_enabled = true`, validate all SOP instances before any egress call. Block the study on violations; record `assurance_blocked` or `assurance_passed` audit events.

  **Requirements:** R4–R11, R13

  **Dependencies:** Unit 1 (DB columns), Unit 2 (shared validation)

  **Files:**
  - Modify: `services/forward_engine/forward_engine/main.py`
  - Modify: `services/forward_engine/pyproject.toml` (add `shared` dependency if needed — verify it's already there)
  - Test: `services/forward_engine/tests/test_main.py`

  **Approach:**
  - Add helper `_load_rule_assurance(conn, org_id: str, alias_id: str) -> tuple[bool, str | None]`:
    ```sql
    SELECT r.assurance_enabled, r.assurance_alert_webhook
    FROM routing_rules r
    JOIN studies s ON s.matched_rule_id = r.id
    WHERE s.org_id = %s AND s.alias_id = %s::uuid
    ```
    Returns `(False, None)` when no matched rule exists (no FK → rule deleted → skip assurance)
  - Add helper `_update_blocked(conn, org_id: str, alias_id: str) -> None`:
    UPDATE studies SET status = `StudyStatus.blocked`, updated_at = now() WHERE org_id = %s AND alias_id = %s AND status = `StudyStatus.forwarding`
  - Add helper `_fire_assurance_alert(webhook_url: str, payload: dict) -> None`:
    Fire-and-forget httpx POST (3-second timeout), swallow all exceptions, log at WARNING. Payload: `{timestamp, alias_id, org_id, destination_name, rule_name, violations_by_sop, summary}`
  - In `_process_forward_job()`, after `_download_anonymised_files()` and before protocol dispatch:
    ```
    assurance_enabled, alert_url = _load_rule_assurance(conn, org_id, alias_id)
    if assurance_enabled:
        violations_by_sop = {}
        warnings_metadata = {}
        for sop_uid, sop_bytes in files:   # files is list[tuple[str, bytes]]
            result = assess_phi_tags(sop_bytes, strict=False)
            if result.violations:
                violations_by_sop[sop_uid] = result.violations
            if result.warnings or result.private_tag_groups:
                warnings_metadata[sop_uid] = {...}
        if violations_by_sop:
            _update_blocked(conn, org_id, alias_id)
            audit_client.record("assurance_blocked", org_id, alias_id, "forward_engine", "failure",
                                metadata={"violations_by_sop": violations_by_sop,
                                          "warnings": warnings_metadata,
                                          "destination_name": dest_name,
                                          "rule_id": rule_id})
            if alert_url:
                _fire_assurance_alert(alert_url, {...})
            redis_client.lrem(FORWARD_JOBS_PROCESSING, 1, raw_job)
            return
        else:
            audit_client.record("assurance_passed", org_id, alias_id, "forward_engine", "success",
                                metadata={"warnings": warnings_metadata})
    ```
  - `_download_anonymised_files()` returns `list[bytes]` — no SOP UIDs. To identify which SOP instance failed in violation metadata, extract `SOPInstanceUID` from the DICOM header inside the validation loop: `ds.SOPInstanceUID` is available after `dcmread(stop_before_pixels=True)` and is already parsed by `assess_phi_tags()`. Return it as part of `AssessmentResult` (add `sop_uid: str` field) or extract it separately in the forward engine loop before calling `assess_phi_tags()`.

  **Patterns to follow:**
  - `_handle_failure()` in `forward_engine/main.py` — same LREM + return pattern
  - `publish_study_status()` fire-and-forget pattern for `_fire_assurance_alert()`
  - `audit_client.record(...)` call sites in the existing forward engine

  **Test scenarios:**
  - Happy path: assurance_enabled=false → validation skipped; study forwarded normally (no regression)
  - Happy path: assurance_enabled=true, all SOP instances clean (all PS3.15 tags absent) → `assurance_passed` audit event; study forwarded
  - Happy path: assurance_enabled=true, PS3.15 tag present but empty string → compliant; study forwarded; warning in audit metadata
  - Error path: assurance_enabled=true, one SOP has `PatientName = "JOHN DOE"` → study blocked; status = `blocked`; `assurance_blocked` audit event with violations; egress NOT called
  - Error path: assurance_enabled=true, multiple SOPs; first SOP clean, second has violation → entire study blocked (not partial forwarding)
  - Error path: `alert_url` set; study blocked → `_fire_assurance_alert()` called with correct payload
  - Error path: `_fire_assurance_alert()` raises network exception → exception swallowed; study still blocked correctly; no crash
  - Edge case: `matched_rule_id` is NULL in studies (rule deleted after anonymisation) → `_load_rule_assurance()` returns `(False, None)` → gate skipped; study forwarded normally
  - Integration: blocked study has status = `blocked` in DB; `assurance_blocked` event in audit log; LREM called on processing queue; no egress call made

  **Verification:**
  - `uv run pytest services/forward_engine -v` passes
  - End-to-end: send DICOM study through a rule with `assurance_enabled=true`; verify `assurance_blocked` audit event appears and study status is `blocked` in dashboard

---

- [x] **Unit 5: Dashboard — assurance toggle and shield in routing rules UI**

  **Goal:** Add the assurance toggle and webhook URL field to the routing rule create/edit form. Show a shield icon on rule cards where assurance is enabled.

  **Requirements:** R3, R16

  **Dependencies:** Unit 3 (gateway API returns assurance fields)

  **Files:**
  - Modify: `services/dashboard/src/app/(protected)/ai-routing/routing-rules/page.tsx`
  - Modify: `services/dashboard/src/components/RuleBuilder.tsx` (read first to understand form field pattern)

  **Approach:**
  - Add `assurance_enabled: boolean` and `assurance_alert_webhook: string | null` to the `RoutingRule` interface in the page
  - Add `assurance_enabled: boolean` and `assurance_alert_webhook?: string` to `RulePayload` in `RuleBuilder`
  - In `RuleBuilder` form: add a toggle/checkbox for "Enable PHI Assurance Gate" with a brief tooltip ("Validates all PS3.15 tags before forwarding — blocks study if any PHI remains")
  - When toggle is on: show a URL input for "Alert Webhook URL (optional)"
  - On rule cards: render a `ShieldCheck` (or `Shield`) icon from lucide-react when `rule.assurance_enabled === true`, aligned with the existing enabled/disabled toggle

  **Patterns to follow:**
  - Existing `enabled` toggle in `RuleBuilder.tsx` for the checkbox pattern
  - Existing `destination_id` / `profile_id` field patterns for form field layout
  - `Lock` icon usage in `profiles/page.tsx` for icon-beside-label pattern

  **Test scenarios:**
  - Happy path: create rule with assurance toggle on and webhook URL → `POST /routing-rules` payload includes `assurance_enabled: true` and `assurance_alert_webhook`
  - Happy path: create rule with assurance toggle off → `assurance_enabled: false`, no webhook URL sent
  - Happy path: edit rule, toggle assurance on → `PATCH` payload updates `assurance_enabled: true`
  - Happy path: rule card with `assurance_enabled: true` → shield icon visible
  - Edge case: webhook URL field hidden when toggle is off; shown only when toggle is on

  **Verification:**
  - Create a rule with assurance enabled; rule card shows shield icon; rule appears in `GET /routing-rules` response with `assurance_enabled: true`

---

- [x] **Unit 6: Dashboard — study detail assurance badge and audit log filter chip**

  **Goal:** Show assurance pass/block status on the study detail page. Add `assurance_blocked` as a filterable incident type in the audit log.

  **Requirements:** R12, R14, R15

  **Dependencies:** Unit 4 (audit events produced), Unit 3 (API returns assurance fields)

  **Files:**
  - Modify: `services/dashboard/src/app/(protected)/audit/_audit-content.tsx` (add filter chip)
  - Modify: study detail page (identify exact path — likely `services/dashboard/src/app/(protected)/studies/[aliasId]/page.tsx` or `_study-content.tsx`)

  **Approach:**
  - Audit log: add `"assurance_blocked"` to `INCIDENT_EVENT_TYPES` tuple; add label `"Assurance Blocked"` to `INCIDENT_LABELS`; add color to `CHIP_COLORS` (e.g., orange `amber-500` family to distinguish from `forwarding_failed` which is also amber — use `orange-500` or `rose-500` to match severity)
  - Study detail page: fetch the study's audit events (or use existing study data); if the study has an `assurance_blocked` event, show a red badge "Assurance: Blocked — [tag list]"; if it has an `assurance_passed` event and no violations, show a green badge "Assurance: Passed"; if the matched rule has `assurance_enabled: false` (or no assurance events), show nothing

  **Patterns to follow:**
  - `INCIDENT_EVENT_TYPES` and `CHIP_COLORS` pattern in `_audit-content.tsx`
  - Outcome badge styling in the audit log table rows (ring-1 ring-inset pattern)

  **Test scenarios:**
  - Happy path: study with `assurance_passed` event → green "Assurance: Passed" badge on detail page
  - Happy path: study with `assurance_blocked` event → red "Assurance: Blocked" badge with tag names
  - Happy path: study with no assurance events (rule had assurance_enabled=false) → no badge shown
  - Happy path: `assurance_blocked` chip in audit log filters → clicking it fetches only assurance_blocked events
  - Edge case: study with both assurance events (passed then blocked on retry) → show most recent

  **Verification:**
  - Study blocked by assurance gate shows violation details on its detail page
  - Audit log `assurance_blocked` filter chip returns only blocked events

## System-Wide Impact

- **Interaction graph:** `_process_forward_job()` gains a pre-dispatch validation step. The `_COMPLETED_STATUSES` frozenset already includes `StudyStatus.blocked`, so orphan recovery handles a block mid-run correctly — a blocked study in `FORWARD_JOBS_PROCESSING` will not be re-queued on restart.
- **Error propagation:** If `assess_phi_tags()` raises `InvalidDicomError`, treat as a violation (same defensive approach as the anon engine's existing `validate_phi_removed()` exception handler). Log at ERROR. Block the study.
- **State lifecycle risks:** The assurance gate transitions `forwarding → blocked`. The existing `_check_forwarding_status()` guard at the top of `_process_forward_job()` prevents double-processing on duplicate jobs. The `_update_blocked()` helper's WHERE clause must include `AND status = 'forwarding'` to be idempotent.
- **API surface parity:** The `RuleCreate` / `RulePatch` Pydantic models and `_row_to_rule()` dict must all be updated together — missing any one of these causes a silent mismatch between reads and writes.
- **Integration coverage:** End-to-end test needed: DICOM study with a PS3.15 violation routed through a rule with `assurance_enabled=true` → verify `blocked` status, `assurance_blocked` audit event, and no egress call made.
- **Unchanged invariants:** Studies on rules with `assurance_enabled=false` (the default) flow through the forward engine without any change to existing behavior. The anon engine's existing `validate_phi_removed()` (strict) check is unchanged — the assurance gate is an additional, independent check in the forward engine only.

## Risks & Dependencies

| Risk | Mitigation |
|------|------------|
| `_download_anonymised_files()` returns `list[bytes]` without SOP UIDs — violation metadata can't identify which SOP failed | Confirmed: returns `list[bytes]` only. Derive SOP UID from `ds.SOPInstanceUID` inside the validation loop (available after `dcmread(stop_before_pixels=True)`). Add `sop_uid: str` to `AssessmentResult` or extract it in the forward engine loop before calling `assess_phi_tags()`. |
| `assess_phi_tags()` performance on large studies (200+ SOPs) — each call does a `dcmread` | `stop_before_pixels=True` means only the header is parsed; expected < 2ms per SOP. Log total validation time at DEBUG level; if > 500ms add a warning. Accept in v1. |
| `assurance_alert_webhook` URL points to internal/private IPs (SSRF risk) | Reuse `_is_ssrf_host()` from `services/gateway/app/routers/destinations.py` in the routing_rules router — same RFC 1918 + loopback deny-list already implemented for AI destination endpoints |
| Manual DB migration required for existing volumes | Document in PR: `psql -f infra/postgres/ledger/migrations/005_assurance_gate.sql`; fresh volumes via `make destroy && make up` pick it up automatically |
| `anon_engine/validation.py` still defines `_PS315_REMOVE_TAGS` locally after Unit 2 | Add a comment in the file clearly noting shared is now the source of truth; plan a follow-up to remove the duplicate in the next cycle |

## Documentation / Operational Notes

- **Migration**: Existing volumes need `005_assurance_gate.sql` applied manually. `make destroy && make up` handles fresh installs.
- **Default behavior**: `assurance_enabled` defaults to `false` — no existing routing rules are affected. Opt-in per rule.
- **Alert webhook SSRF**: The gateway routing_rules router must validate `assurance_alert_webhook` URLs using `_is_ssrf_host()` from `services/gateway/app/routers/destinations.py` (already implements RFC 1918 + loopback + link-local check). Import or inline the helper in `routing_rules.py` — reject any webhook URL that resolves to a private or internal address.
- **Monitoring**: Add `assurance_blocked_total` and `assurance_passed_total` Prometheus counters in the forward engine's metrics so operators can alert on a spike in blocked studies.

## Sources & References

- **Origin document**: [docs/brainstorms/2026-04-13-002-routing-assurance-gate-requirements.md](../brainstorms/2026-04-13-002-routing-assurance-gate-requirements.md)
- `services/forward_engine/forward_engine/main.py` — `_process_forward_job()`, `_handle_failure()`
- `services/anon_engine/anon_engine/validation.py` — `validate_phi_removed()`, `_PS315_REMOVE_TAGS`
- `infra/postgres/ledger/migrations/004_ai_routing_tables.sql` — `routing_rules` schema
- `services/gateway/app/routers/routing_rules.py` — `RuleCreate`, `RulePatch`, `_row_to_rule()`
- `services/dashboard/src/app/(protected)/ai-routing/routing-rules/page.tsx` — routing rules UI
- `services/dashboard/src/app/(protected)/audit/_audit-content.tsx` — incident filter chips
