---
title: "refactor: Remove REST protocol — keep C-STORE and STOW-RS only"
type: refactor
status: completed
date: 2026-04-14
origin: docs/brainstorms/2026-04-14-004-remove-rest-protocol-requirements.md
---

# refactor: Remove REST protocol — keep C-STORE and STOW-RS only

## Overview

Remove the "REST API" protocol option from destination configuration. The platform will
support exactly two protocols: DICOM C-STORE (`cstore`) and DICOMweb STOW-RS (`dicomweb`).
All existing `rest` destinations are migrated to `dicomweb` before the constraint is tightened.

## Problem Frame

The REST (ZIP-over-HTTP) protocol was added speculatively. No real clinical AI vendor uses
it — on-prem vendors use C-STORE, cloud platforms use STOW-RS. The option creates user
confusion and carries dead code across the stack (UI, gateway, forward engine, DB).

## Requirements Trace

- R1. Protocol dropdown shows only C-STORE and STOW-RS
- R2. `Protocol` TypeScript type: `'cstore' | 'dicomweb'`
- R3. `isWebProtocol` logic collapses to `dicomweb`-only check
- R4. `_VALID_PROTOCOLS` = `{"dicomweb", "cstore"}`
- R5. Gateway `rest`-specific validation merges into `dicomweb` branch
- R6. `send_rest()` deleted from forward engine
- R7. `rest` dispatch branch and import removed from forward engine
- R8. DB CHECK constraint updated to `('dicomweb', 'cstore')`
- R9. Migration converts existing `protocol = 'rest'` rows to `dicomweb`
- R10. Test fixtures using `protocol = "rest"` updated

## Scope Boundaries

- No changes to auth_type options, credential fields, or STOW-RS behavior
- No changes to C-STORE delivery logic
- AWS SigV4 support is out of scope
- Init SQL (`infra/postgres/ledger/init/01_schema.sql`) is updated in parallel with the migration for consistency on fresh installs

## Context & Research

### Relevant Code and Patterns

- Protocol validation: `services/gateway/app/routers/destinations.py` — `_VALID_PROTOCOLS` frozenset at top of file; validation/connectivity branches at lines ~93 and ~531
- REST send function: `services/forward_engine/forward_engine/egress.py` — `send_rest()` (lines ~88-126)
- Forward engine dispatch: `services/forward_engine/forward_engine/main.py` — `send_rest` import (line ~41), `elif protocol == "rest":` branch (lines ~414-422)
- Dashboard form: `services/dashboard/src/components/DestinationForm.tsx` — `Protocol` type (line ~7-9), dropdown options (lines ~208-211), `isWebProtocol` (line ~88)
- DB schema: `infra/postgres/ledger/init/01_schema.sql` — CHECK constraint on `ai_destinations.protocol`
- DB migration: `infra/postgres/ledger/migrations/004_ai_routing_tables.sql` — same CHECK constraint
- Tests: `services/gateway/tests/test_destinations.py` — default fixture at line 61 uses `protocol="rest"`; additional inline uses at lines 116, 163, 182, 204, 238

### Institutional Learnings

- No Alembic — schema changes require a new numbered migration script under `infra/postgres/ledger/migrations/` **and** an update to `infra/postgres/ledger/init/01_schema.sql`. See CLAUDE.md gotcha #8.
- `make destroy && make up` always produces a fully up-to-date schema from init scripts.

## Key Technical Decisions

- **Migration before constraint change**: The migration script runs `UPDATE ... SET protocol = 'dicomweb' WHERE protocol = 'rest'` first, then drops and re-adds the CHECK. This avoids constraint violation on existing rows.
- **Merge `rest` validation into `dicomweb` — don't duplicate**: In `destinations.py`, the REST validation path was identical to `dicomweb` (same endpoint_url + HTTPS check, same HEAD connectivity test). Collapse the condition to `if protocol == "dicomweb":` — no new branch needed.
- **Delete `send_rest` entirely**: Not migrated to a new name, not kept as dead code. Forward engine dispatch raises `RuntimeError` for any unrecognised protocol, so removing the branch is safe.

## Implementation Units

- [ ] **Unit 1: Database migration**

  **Goal:** Migrate existing `rest` rows to `dicomweb` and tighten the CHECK constraint.

  **Requirements:** R8, R9

  **Dependencies:** None — runs first

  **Files:**
  - Create: `infra/postgres/ledger/migrations/007_remove_rest_protocol.sql`
  - Modify: `infra/postgres/ledger/init/01_schema.sql`

  **Approach:**
  - Migration script: `UPDATE ai_destinations SET protocol = 'dicomweb' WHERE protocol = 'rest';` followed by `ALTER TABLE ai_destinations DROP CONSTRAINT <constraint_name>; ALTER TABLE ai_destinations ADD CONSTRAINT ... CHECK (protocol IN ('dicomweb', 'cstore'));`
  - Verify the existing CHECK constraint name in the init SQL before writing the ALTER — match it exactly
  - Update the same CHECK in `init/01_schema.sql` so fresh installs are consistent

  **Patterns to follow:**
  - `infra/postgres/ledger/migrations/006_result_delivery.sql` for migration file structure

  **Test scenarios:**
  - Happy path: migration runs cleanly on a DB with zero `rest` rows (no-op UPDATE, constraint applied)
  - Happy path: migration runs cleanly on a DB with one or more `rest` rows — those rows become `dicomweb`
  - Edge case: running the migration twice is safe (idempotent UPDATE; re-adding a constraint that already exists should be guarded with `IF NOT EXISTS` or `DROP IF EXISTS`)

  **Verification:**
  - `SELECT protocol, COUNT(*) FROM ai_destinations GROUP BY protocol;` returns no `rest` rows after migration
  - Inserting a row with `protocol = 'rest'` fails with a constraint violation
  - `infra/postgres/ledger/init/01_schema.sql` CHECK no longer mentions `'rest'`

---

- [ ] **Unit 2: Gateway backend cleanup**

  **Goal:** Remove `rest` from valid protocol set and collapse REST-specific branches.

  **Requirements:** R4, R5

  **Dependencies:** Unit 1 (schema must be aligned before API accepts requests)

  **Files:**
  - Modify: `services/gateway/app/routers/destinations.py`
  - Test: `services/gateway/tests/test_destinations.py`

  **Approach:**
  - `_VALID_PROTOCOLS = frozenset({"dicomweb", "cstore"})`
  - In the endpoint-URL validation helper: change `if protocol in ("dicomweb", "rest"):` → `if protocol == "dicomweb":`
  - In the connectivity-test handler: same collapse
  - The error message for invalid protocol will now list only `cstore, dicomweb`

  **Patterns to follow:**
  - Existing `_VALID_PROTOCOLS` frozenset pattern in `destinations.py`

  **Test scenarios:**
  - Happy path: `POST /destinations` with `protocol="dicomweb"` still accepted
  - Happy path: `POST /destinations` with `protocol="cstore"` still accepted
  - Error path: `POST /destinations` with `protocol="rest"` returns 422 with `invalid_protocol` code
  - Error path: `POST /destinations` with `protocol="ftp"` still returns 422 (existing coverage should pass)
  - Happy path: connectivity test endpoint still works for `dicomweb` destinations

  **Verification:**
  - `uv run pytest services/gateway -v` passes with no `rest`-related failures

---

- [ ] **Unit 3: Forward engine cleanup**

  **Goal:** Delete `send_rest` and remove `rest` dispatch branch.

  **Requirements:** R6, R7

  **Dependencies:** Unit 1 — no DB rows can carry `protocol='rest'` by this point

  **Files:**
  - Modify: `services/forward_engine/forward_engine/egress.py`
  - Modify: `services/forward_engine/forward_engine/main.py`

  **Approach:**
  - Delete the `send_rest()` function from `egress.py` entirely
  - In `main.py`: remove `from .egress import ... send_rest` (or remove `send_rest` from the import tuple)
  - Remove the `elif protocol == "rest": send_rest(...)` branch from the dispatch block
  - The existing `else: raise RuntimeError(f"Unknown protocol: {protocol!r}")` remains as the safety net

  **Patterns to follow:**
  - The `send_dicomweb` and `send_cstore` functions in `egress.py` as the pattern for what remains

  **Test scenarios:**
  - Integration: forward engine dispatches a job with `protocol="dicomweb"` — `send_dicomweb` is called (not `send_rest`)
  - Integration: forward engine dispatches a job with `protocol="cstore"` — `send_cstore` is called
  - Error path: forward engine receives a job with `protocol="rest"` — `RuntimeError` is raised (this validates the guard still works; in production this path is unreachable after the migration)

  **Verification:**
  - `send_rest` does not appear anywhere in `egress.py` or `main.py`
  - `uv run pytest services/forward_engine -v` passes

---

- [ ] **Unit 4: Dashboard UI**

  **Goal:** Remove REST API from the protocol dropdown and simplify related logic.

  **Requirements:** R1, R2, R3

  **Dependencies:** Unit 2 (API no longer accepts `rest` — UI should not offer it)

  **Files:**
  - Modify: `services/dashboard/src/components/DestinationForm.tsx`

  **Approach:**
  - `Protocol` type: `'cstore' | 'dicomweb'`
  - Remove `<option value="rest">REST API</option>` from the dropdown
  - `isWebProtocol`: simplify to `protocol === 'dicomweb'` (remove `|| protocol === 'rest'`)
  - Check for any other `rest`-conditional branches in the component and remove them

  **Patterns to follow:**
  - Existing `dicomweb` conditional rendering in `DestinationForm.tsx`

  **Test scenarios:**
  - Happy path: form renders with exactly two protocol options — "DICOMweb (STOW-RS)" and "DICOM C-STORE"
  - Happy path: selecting STOW-RS shows endpoint URL + auth fields
  - Happy path: selecting C-STORE shows AE title + host + port fields
  - Edge case: no "REST API" option exists in the rendered dropdown (regression guard)

  **Verification:**
  - The protocol dropdown renders exactly two options in the browser
  - TypeScript compilation succeeds (`cd services/dashboard && npm run build` or `npm test`)

---

- [ ] **Unit 5: Test fixture updates**

  **Goal:** Update `test_destinations.py` fixtures and inline test data to stop using `protocol="rest"`.

  **Requirements:** R10

  **Dependencies:** Unit 2

  **Files:**
  - Modify: `services/gateway/tests/test_destinations.py`

  **Approach:**
  - Default fixture at line 61: change `protocol: str = "rest"` → `protocol: str = "dicomweb"`
  - Inline test payloads at lines 116, 163, 182, 204, 238: change each `"protocol": "rest"` to `"protocol": "dicomweb"` (they all use URL-based payloads compatible with `dicomweb`)
  - The existing `test_create_destination_invalid_protocol` test at line 347 uses `"ftp"` — leave unchanged; it already covers the unknown-protocol error path
  - Add one new test: `POST` with `protocol="rest"` returns 422 with `invalid_protocol` code (confirms REST is now explicitly rejected)

  **Patterns to follow:**
  - Existing fixture pattern in `test_destinations.py` `_dest_payload` function

  **Test scenarios:**
  - Happy path: default fixture creates a `dicomweb` destination successfully
  - Error path: `protocol="rest"` now returns 422 (new test)

  **Verification:**
  - `uv run pytest services/gateway/tests/test_destinations.py -v` passes with all tests green
  - No remaining `"rest"` string in the test file (except in the new negative test asserting rejection)

## System-Wide Impact

- **Interaction graph:** No callbacks or middleware involved. The change is pure removal from: TypeScript UI type → API validation → forward engine dispatch → DB constraint.
- **Unchanged invariants:** STOW-RS (`dicomweb`) and C-STORE behavior are entirely untouched. Existing `dicomweb` and `cstore` destinations continue to work exactly as before.
- **State lifecycle risks:** Migration runs UPDATE before constraint change — no window where constraint and data are inconsistent.
- **API surface parity:** No agent/CLI interface for destinations — UI-only entry point.

## Risks & Dependencies

| Risk | Mitigation |
|------|------------|
| Existing `rest` destination rows break forward engine before migration runs | Unit 1 (migration) must ship first; it has no code dependencies, deploy it independently |
| CHECK constraint name differs between init SQL and actual DB | Read the exact constraint name from init SQL before writing the ALTER statement in the migration |
| Dashboard TypeScript compilation fails on narrowed `Protocol` type | Run `npm run build` in Unit 4 verification; fix any remaining `rest` references the TS compiler catches |

## Sources & References

- **Origin document:** [docs/brainstorms/2026-04-14-004-remove-rest-protocol-requirements.md](../brainstorms/2026-04-14-004-remove-rest-protocol-requirements.md)
- Gateway destinations router: `services/gateway/app/routers/destinations.py`
- Forward engine egress: `services/forward_engine/forward_engine/egress.py`
- Forward engine dispatch: `services/forward_engine/forward_engine/main.py`
- Dashboard form: `services/dashboard/src/components/DestinationForm.tsx`
- DB init: `infra/postgres/ledger/init/01_schema.sql`
- DB migration template: `infra/postgres/ledger/migrations/006_result_delivery.sql`
