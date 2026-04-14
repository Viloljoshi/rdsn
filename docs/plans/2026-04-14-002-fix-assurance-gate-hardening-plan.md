---
title: "fix: Assurance Gate Hardening — sequence walking, dummy values, unblock path, runbook"
type: fix
status: completed
date: 2026-04-14
origin: docs/brainstorms/2026-04-14-003-assurance-gate-hardening-requirements.md
deepened: 2026-04-14
---

# fix: Assurance Gate Hardening

## Overview

Four post-implementation gaps in the assurance gate are fixed in this plan: (1) the
validator does not recurse into DICOM sequences — PHI inside nested sequences passes
undetected; (2) dummy values written by the anon engine are not in the validation
allow-list, causing false positives on correctly anonymised files; (3) blocked studies
have no recovery path — an admin endpoint and dashboard button are needed to re-queue
them; (4) the private-tag scope limitation is undocumented in the compliance runbook.
The platform is adequate for demo; these fixes are required before any production
compliance claim.

## Problem Frame

The assurance gate was implemented to catch residual PHI before forwarding to AI
vendors. The code review identified that `assess_phi_tags()` in the shared validation
module only checks top-level DICOM tags — it never recurses into sequences such as
`RequestedProcedureSequence` or `ReferencedStudySequence`, which regularly carry PHI
child tags. Separately, the dummy-value allow-list (`_KNOWN_DUMMY_STRINGS`) is a
duplicate of the anon engine's `_VR_DUMMY_VALUES` that has drifted out of sync,
causing `ANONYMOUS^ANONYMOUS`, `19000101`, and other correctly-written dummy values to
be flagged as violations. Both bugs are in `packages/shared/shared/validation.py`.

Operationally, blocked studies have no programmatic recovery path — the original
requirements (R12 of `2026-04-13-002`) deferred the mechanism to planning, and it was
not implemented. An admin must currently perform manual Redis intervention to unblock.
Finally, the non-blocking behavior for private tags is correct but its scope limitation
(vendor private groups can carry plain-text PHI that the gate does not inspect) is
nowhere documented.

(see origin: docs/brainstorms/2026-04-14-003-assurance-gate-hardening-requirements.md)

## Requirements Trace

- R1. `assess_phi_tags()` MUST recurse into nested DICOM sequences via `ds.walk()` — same pattern used by `anonymise.py`.
- R2. `_KNOWN_DUMMY_STRINGS` MUST include all values written by `_VR_DUMMY_VALUES` (`19000101`, `19000101000000.000000`, `anonymous^anonymous`, `000000.000000`, `000y`, `anon`).
- R3. A single source of truth for dummy values MUST be established — no duplicated lists that can drift.
- R4. `PATCH /studies/{alias_id}/unblock` (admin only) — transitions `blocked → received`, re-enqueues in `ANON_JOBS`, returns `{"alias_id": ..., "status": "received"}`.
- R5. The endpoint returns 403 for readonly users, 404 for unknown alias, 409 if status is not `blocked`.
- R6. Dashboard study detail page shows an **Unblock** button for `blocked` studies visible to admin users only; hidden for readonly users.
- R7. Compliance runbook documents the private tag scope limitation with vendor group IDs and admin guidance.

## Scope Boundaries

- The legacy `services/anon_engine/anon_engine/validation.py` is NOT updated — the shared module is authoritative.
- Private tag content inspection (reading element values to detect PHI) is out of scope.
- Pixel-burned PHI detection remains out of scope.
- Per-tag strictness overrides remain out of scope.
- The unblock endpoint re-enters `ANON_JOBS` only — no destination or profile override.

## Context & Research

### Relevant Code and Patterns

- **`ds.walk()` pattern**: `services/anon_engine/anon_engine/anonymise.py` — `_make_action_callback()` returns a `callback(ds: Dataset, element: DataElement) -> None` passed to `ds.walk(callback)`. First arg is the immediate parent dataset (needed for deletion); second arg is the element. For read-only checks, only `element` is used.
- **Assurance gate validation**: `packages/shared/shared/validation.py` — `assess_phi_tags()`, `_is_dummy_value()`, `_KNOWN_DUMMY_STRINGS`. Test file: `packages/shared/tests/test_validation.py`.
- **`_VR_DUMMY_VALUES`**: `services/anon_engine/anon_engine/anonymise.py` lines 113–133 — canonical dummy value map. Must become the source of truth for `_KNOWN_DUMMY_STRINGS`.
- **Admin enforcement pattern**: `services/gateway/app/routers/review.py` — `approve_review` and `reject_review` handlers use `user: dict = Depends(require_admin)` per-handler on a mixed-access router. Same pattern applies here.
- **Status transition + re-queue pattern**: `services/gateway/app/routers/review.py` `approve_review` — `fetchrow` → 404 guard → `execute(UPDATE)` → `UPDATE 0` guard → `rdb.rpush(queue, json.dumps(job))` → return status. ANON_JOBS enqueue: `json.dumps({"org_id": org_id, "study_uid": study_instance_uid})` (key is `"study_uid"` not `"study_instance_uid"` — matches anon engine consumer).
- **CORS allowlist**: `services/gateway/app/main.py` line 91 — `allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"]`. `PATCH` is absent and must be added alongside the new endpoint.
- **Dashboard conditional rendering**: `services/dashboard/src/app/(protected)/studies/[aliasId]/page.tsx` — restore section uses `{canRestore && ...}` conditional render (not just disable). Mutation calls use `apiFetch(url, { method })` then `mutate()` after `res.ok`.
- **Auth context / JWT role**: `services/dashboard/src/contexts/auth-context.tsx` — currently exposes `isAuthenticated` only. JWT payload is accessible via `authToken.get()` (raw token string); role is decoded as `JSON.parse(atob(token.split('.')[1])).role`.
- **Queue names constant**: `packages/shared/shared/queue_names.py` — single source of truth for `ANON_JOBS` and other queue names.

### Institutional Learnings

- **uv workspace shared import**: Both `dependencies = ["shared"]` AND a `[tool.uv.sources]` block pointing to the workspace path are required in `pyproject.toml`. Missing the sources block causes `ModuleNotFoundError` at build time. (`docs/solutions/integration-issues/redis-to-http-webhooks-refactor-2026-04-02.md`)
- **RPUSH job serialization**: Never re-serialize a parsed job dict before calling `LREM` — JSON key ordering differences cause 0 matches. Always use `json.dumps()` fresh, not re-encoded bytes. (`CLAUDE.md` gotcha #4)
- **Private tag ordering**: `ds.remove_private_tags()` must come **before** embedding the alias in the private block in `anonymise.py` — this is not changed by this plan but must be preserved.

## Key Technical Decisions

- **`_VR_DUMMY_VALUES` moves to `packages/shared`**: The dummy value map is currently defined in `anon_engine/anonymise.py` and duplicated (in approximate form) in `shared/validation.py`. Moving the definition to `shared/validation.py` (or `shared/anon_constants.py`) and having `anonymise.py` import it makes the shared module the source of truth and eliminates drift. `_KNOWN_DUMMY_STRINGS` is then derived programmatically as `frozenset({str(v).lower() for v in _VR_DUMMY_VALUES.values() if isinstance(v, str)} | {"", "^", "unknown", "removed", "none"})`. This eliminates the possibility of future drift while keeping the validation module self-contained.
- **`ds.walk()` for validation, `ds` (immediate parent) not needed**: In `assess_phi_tags()` the walk callback only reads element values — it does not delete or modify. The `ds` (parent) argument from `walk(callback(ds, elem))` is ignored. Private-tag detection inside sequences is left to the existing top-level loop (out of scope per R7).
- **Re-enter `ANON_JOBS` on unblock, not `DELIVER_JOBS`**: The unblock endpoint transitions status to `received` and enqueues in `ANON_JOBS`, not `deliver_jobs`. Rationale: a study was blocked because residual PHI was detected. The most likely admin remediation is a corrected PACS resend or profile update. Re-anonymising catches any upstream change; skipping to deliver would bypass the fix. (see origin: Key Decisions)
- **Per-handler `require_admin` on the studies router**: `studies.py` uses a router-level `get_current_user` dependency (all routes require auth). The new unblock handler adds `Depends(require_admin)` at the handler level — consistent with the `review.py` approve/reject pattern for admin-only mutations on a mixed-access router.
- **JWT role decoded in `auth-context.tsx`**: The brainstorm requires hiding the Unblock button from readonly users. The `auth-context` currently exposes no role. The minimal change is to decode the JWT payload in `login()` and `useEffect()`, add `role: string | null` to `AuthContextValue`, and expose it via `useAuth()`. The component then checks `role === 'admin'` — no server round-trip needed.
- **Merge conflict in `page.tsx` must be resolved first**: A `<<<<<<< HEAD` / `>>>>>>> 8f60ecca` conflict exists on lines 10–29 of the study detail page. The HEAD side includes `ShieldX` (suitable for the unblock action) and `ShieldCheck`. The HEAD side is the correct resolution — keep it. This is Unit 1 and blocks Unit 5.

## Open Questions

### Resolved During Planning

- **Should `_VR_DUMMY_VALUES` live in `shared/validation.py` or a new `shared/anon_constants.py`?** → `shared/validation.py`. Adding a new file for a single dict adds a module boundary that doesn't carry its weight — the dummy values are intrinsically part of validation logic.
- **Should blocked studies re-enter `ANON_JOBS` or `DELIVER_JOBS` after unblock?** → `ANON_JOBS`. Full re-anonymisation is safer than re-forwarding, per the key decisions above. (see origin: Key Decisions)
- **How should the PATCH CORS gap be fixed?** → Add `"PATCH"` to `allow_methods` in `gateway/app/main.py` when the endpoint is added (Unit 3).
- **409 vs 400 for a non-blocked unblock attempt?** → 409 (Conflict). Signals a valid operation blocked by current state — consistent with REST conventions for state-machine transitions. (see origin: Key Decisions)

### Deferred to Implementation

- **Performance of `ds.walk()` inline in the forward engine**: The brainstorm flags a potential 500ms-per-study concern at 200+ SOPs. Benchmark during implementation; if the walk adds unacceptable latency, move it to a pre-association thread. The plan does not pre-commit to threading.
- **Whether to walk private tags inside sequences**: Currently, private-tag group collection (`for elem in ds: if elem.tag.is_private`) is a top-level loop. Extending it to `ds.walk()` would catch nested private blocks but is outside R7 scope. Implementer may choose to align it with the PS3.15 walk in the same pass if it adds no complexity.

## High-Level Technical Design

> *This illustrates the intended approach and is directional guidance for review, not implementation specification. The implementing agent should treat it as context, not code to reproduce.*

**Dummy-value single source of truth (Units 2 + 3):**

```
packages/shared/shared/validation.py
  ├── _VR_DUMMY_VALUES: dict[str, Any]   ← moved from anonymise.py
  ├── _KNOWN_DUMMY_STRINGS = frozenset(
  │       {str(v).lower() for v in _VR_DUMMY_VALUES.values() if isinstance(v, str)}
  │       | {"", "^", "unknown", "removed", "none"}
  │   )
  └── assess_phi_tags()  ←  ds.walk() replaces flat loop

services/anon_engine/anon_engine/anonymise.py
  └── from shared.validation import _VR_DUMMY_VALUES   ← import, no local def
```

**Sequence walk in `assess_phi_tags()` (Unit 3):**

```
Before: for tag, keyword in _PS315_REMOVE_TAGS.items(): if tag not in ds: continue
After:  ds.walk(lambda ds_inner, elem: check elem if elem.tag in _PS315_REMOVE_TAGS)
```

The walk callback closes over the `violations`, `warnings`, `strict` locals. The private-tag loop remains a top-level scan (scope boundary).

**Unblock flow (Unit 4):**

```
PATCH /studies/{alias_id}/unblock  (require_admin)
  1. fetchrow → 404 if missing
  2. check status == blocked → 409 if not
  3. UPDATE studies SET status='received' WHERE alias_id AND status='blocked'
  4. UPDATE 0 guard → 409 (concurrent update)
  5. rdb.rpush(ANON_JOBS, json.dumps({"org_id": ..., "study_uid": ...}))
  6. publish audit event: "unblock_requested"
  7. return {"alias_id": ..., "status": "received"}
```

**Dashboard role decoding (Unit 5):**

```
auth-context.tsx
  AuthContextValue: add role: string | null
  login(token): decode JWT → setRole(payload.role)
  useEffect: if token → decode → setRole

page.tsx
  const { role } = useAuth()
  const canUnblock = study?.status === 'blocked' && role === 'admin'
  {canUnblock && <UnblockButton onClick={handleUnblock} />}
```

## Implementation Units

- [ ] **Unit 1: Resolve merge conflict in study detail page**

**Goal:** Remove the `<<<<<<< HEAD` / `=======` / `>>>>>>> 8f60ecca` conflict block from the import section of the study detail page so the file compiles and subsequent units can add new imports cleanly.

**Requirements:** Prerequisite for R6 (dashboard unblock button).

**Dependencies:** None.

**Files:**
- Modify: `services/dashboard/src/app/(protected)/studies/[aliasId]/page.tsx`

**Approach:**
- Keep the HEAD side of the conflict: `import { ArrowLeft, Download, Loader2, Upload, Clock, Hash, Calendar, ShieldCheck, ShieldX, FlaskConical } from 'lucide-react'`
- Delete the `<<<<<<< HEAD`, `=======`, and `>>>>>>> 8f60ecca...` markers and the incoming branch's import block.
- Verify the file compiles (`npm run build` or `tsc --noEmit`).

**Patterns to follow:**
- Other pages in `services/dashboard/src/app/(protected)/` for import style.

**Test scenarios:**
- Happy path: TypeScript compilation passes with no import errors after conflict resolution.
- Edge case: All icon names referenced in JSX (`ShieldCheck`, `ShieldX`, etc.) resolve to named exports from `lucide-react`.

**Verification:**
- `tsc --noEmit` in `services/dashboard/` reports no errors on `page.tsx`.
- The study detail page renders without a runtime error when visited.

---

- [ ] **Unit 2: Move `_VR_DUMMY_VALUES` to shared and derive `_KNOWN_DUMMY_STRINGS` from it**

**Goal:** Establish a single source of truth for dummy values. Move `_VR_DUMMY_VALUES` into `packages/shared/shared/validation.py`, derive `_KNOWN_DUMMY_STRINGS` programmatically from it, and update `anonymise.py` to import the map from shared.

**Requirements:** R2, R3.

**Dependencies:** None (no runtime dependency change; `anon_engine` already depends on `shared`).

**Files:**
- Modify: `packages/shared/shared/validation.py`
- Modify: `services/anon_engine/anon_engine/anonymise.py`
- Test: `packages/shared/tests/test_validation.py`
- Test: `services/anon_engine/tests/test_anonymise.py` (verify import still works)

**Approach:**
- Add `_VR_DUMMY_VALUES: dict[str, Any]` to `shared/validation.py`, copied exactly from `anonymise.py`.
- Replace the hand-written `_KNOWN_DUMMY_STRINGS` frozenset with a derived version: `frozenset({str(v).lower() for v in _VR_DUMMY_VALUES.values() if isinstance(v, str)} | {"", "^", "^^^^^", "unknown", "removed", "none"})`. This automatically includes `"19000101"`, `"19000101000000.000000"`, `"000000.000000"`, `"anonymous^anonymous"`, `"anon"`, `"000y"`.
- In `anonymise.py`, remove the local `_VR_DUMMY_VALUES` definition and add an import from `shared.validation`.
- Verify `anon_engine` already lists `shared` in `dependencies` and `[tool.uv.sources]` (institutional learning — both are required).

**Execution note:** Start with a failing test that asserts `_is_dummy_value("19000101")` returns `True`, `_is_dummy_value("ANONYMOUS^ANONYMOUS")` returns `True`. Confirm they fail before the fix, pass after.

**Patterns to follow:**
- `packages/shared/shared/queue_names.py` — module-level constant pattern.
- `services/anon_engine/anon_engine/anonymise.py` lines 113–133 — exact `_VR_DUMMY_VALUES` to move.

**Test scenarios:**
- Happy path: `_is_dummy_value("19000101")` → `True`
- Happy path: `_is_dummy_value("ANONYMOUS^ANONYMOUS")` → `True`
- Happy path: `_is_dummy_value("19000101000000.000000")` → `True`
- Happy path: `_is_dummy_value("000000.000000")` → `True`
- Happy path: `_is_dummy_value("000Y")` → `True` (case insensitive)
- Happy path: `_is_dummy_value("ANON")` → `True`
- Happy path: `_is_dummy_value("000Y")` → `True`
- Edge case: `_is_dummy_value("")` → `True` (empty string remains dummy)
- Edge case: `_is_dummy_value("John^Smith")` → `False` (real PN not confused)
- Edge case: `_is_dummy_value("20230115")` → `False` (real date not confused)
- Integration: `assess_phi_tags()` on a correctly anonymised file with `PatientBirthDate = "19000101"` and `PatientName = "ANONYMOUS^ANONYMOUS"` → zero violations, those tags appear in `warnings` at most.

**Verification:**
- `uv run pytest packages/ -v` passes.
- `uv run pytest services/anon_engine -v` passes (no import regressions from `_VR_DUMMY_VALUES` move).

---

- [ ] **Unit 3: Fix sequence walking in `assess_phi_tags()`**

**Goal:** Replace the flat top-level tag loop in `assess_phi_tags()` with `ds.walk()` so that PS3.15 tags nested inside DICOM sequences are detected as violations.

**Requirements:** R1.

**Dependencies:** Unit 2 (dummy-value source of truth must be in place; the walk callback closes over the same `_is_dummy_value` logic).

**Files:**
- Modify: `packages/shared/shared/validation.py`
- Test: `packages/shared/tests/test_validation.py`

**Approach:**
- Replace `for tag, keyword in _PS315_REMOVE_TAGS.items(): if tag not in ds: continue` with a closure or inner function that is passed to `ds.walk()`.
- The walk callback receives `(ds_inner: Dataset, element: DataElement)`. `ds_inner` (the immediate parent) is not needed for read-only checks — use only `element.tag` and `element.value`.
- The callback appends to the `violations` / `warnings` lists that are local to `assess_phi_tags()` — these are mutable and accessible via closure.
- The private-tag collection loop (`for elem in ds: if elem.tag.is_private`) stays as a top-level scan (R7 scope boundary — private tags inside sequences are out of scope).
- A tag that appears in both a top-level position and inside a sequence should only be counted once — deduplicate `violations` and `warnings` by converting to a set before sorting.

**Execution note:** Write a failing test using `_make_dicom_bytes()` with a `RequestedProcedureSequence` item that contains a `PatientName` child tag. Confirm it fails before the walk fix, passes after.

**Patterns to follow:**
- `services/anon_engine/anon_engine/anonymise.py` — `_make_action_callback()` and the `ds.walk(callback)` call. The walk closure pattern is identical; only the action (read vs. mutate) differs.

**Test scenarios:**
- Happy path: `PatientName` nested inside `RequestedProcedureSequence` item → violation detected (strict mode).
- Happy path: `PatientName` nested inside `ReferencedStudySequence` item → violation detected (strict mode).
- Happy path: Top-level `PatientName` present → violation still detected (regression check).
- Happy path: `PatientName` inside sequence with dummy value `ANONYMOUS^ANONYMOUS` → warning, not violation (non-strict mode).
- Edge case: Empty `RequestedProcedureSequence` (zero items) → no violation, no crash.
- Edge case: Deeply nested sequence (sequence within a sequence) → `ds.walk()` recurses automatically; verify no double-counting.
- Edge case: Same PS3.15 tag present at both top level and inside a sequence → tag appears once in `violations`, not twice.
- Integration: A file that previously passed assurance (sequence PHI undetected) now blocks correctly; a file with no sequence PHI still passes.

**Verification:**
- `uv run pytest packages/ -v -k validation` passes, including new sequence-walk tests.
- The existing `assess_phi_tags()` tests all continue to pass (no regression in top-level detection).

---

- [ ] **Unit 4: Add PATCH /studies/{alias_id}/unblock gateway endpoint**

**Goal:** Add an admin-only endpoint that transitions a `blocked` study to `received`, re-enqueues it in `ANON_JOBS`, and publishes an audit event.

**Requirements:** R4, R5.

**Dependencies:** None (Units 1–3 are independent).

**Files:**
- Modify: `services/gateway/app/routers/studies.py`
- Modify: `services/gateway/app/main.py` (add `"PATCH"` to `allow_methods`)
- Test: `services/gateway/tests/test_studies.py`
- Test: `services/gateway/tests/test_rbac.py`

**Approach:**
- Add `@router.patch("/{alias_id}/unblock")` handler to `studies.py` with `user: dict = Depends(require_admin)` per-handler (mirrors `review.py` approve/reject pattern).
- Import `require_admin` from `..dependencies` (same import already used in `review.py`).
- Flow: `fetchrow` by `org_id + alias_id::uuid` → 404 if not found → 409 if `status != blocked` → `execute(UPDATE status=received WHERE status=blocked)` → `UPDATE 0` guard (concurrent update) → `rdb.rpush(ANON_JOBS, json.dumps({"org_id": ..., "study_uid": row["study_instance_uid"]}))` → fire-and-forget audit event → return `{"alias_id": alias_id, "status": "received"}`.
- Job payload key is `"study_uid"` (not `"study_instance_uid"`) — verified against `anon_engine/main.py` `_process_job` line 576: `study_uid = job["study_uid"]`. Optional `"profile_id"` key is supported but not required for the unblock case.
- **rpush failure and the stale-scan gap**: The anon engine's stale-scan (`_scan_stale_anonymising`) only queries `status = 'anonymising'` — NOT `received`. If the `UPDATE` succeeds but `rpush` raises (network error), the study lands at `received` with no job and will wait indefinitely. Mitigation: wrap the `rpush` call in a try/except; on failure, rollback the status to `blocked` with a second `UPDATE`. This is the compensating-write pattern — no distributed transaction needed. Alternatively, after `rpush` succeeds, verify the return value is a positive integer (queue length). Log at `error` level and re-raise if the rollback also fails.
- **Audit event publish**: Fire-and-forget — wrap in try/except, log at `warning` on failure. A slow or unavailable audit service must never delay the `200 OK` response or roll back the status change. This mirrors the webhook alert pattern in the forward engine (`shared.event_publisher.publish_study_status()`).
- Add `"PATCH"` to `allow_methods` in `create_app()` in `main.py` — required for the CORS preflight to succeed from the dashboard.

**Patterns to follow:**
- `services/gateway/app/routers/review.py` — `approve_review` handler (exact template: fetchrow, 404 guard, execute UPDATE, UPDATE 0 guard, rpush, return status).
- `services/gateway/app/routers/studies.py` — existing error helper `_err()` for consistent error response shape.

**Test scenarios:**
- Happy path: Admin calls `PATCH /studies/{alias_id}/unblock` on a `blocked` study → 200, `{"status": "received"}`, study row updated, `ANON_JOBS` contains one job with correct `org_id` and `study_uid`.
- Error path: Non-existent `alias_id` → 404 with `study_not_found` code.
- Error path: Study is `anonymised` (not blocked) → 409 with `not_blocked` code.
- Error path: Study is `received` (not blocked) → 409.
- RBAC: `readonly` user calls unblock → 403.
- RBAC: Unauthenticated request → 401.
- Edge case: Concurrent unblock (race on the UPDATE → `UPDATE 0`) → 409.
- Integration: After unblock, `GET /studies/{alias_id}` returns `status: received`.

**Verification:**
- `uv run pytest services/gateway -v -k unblock` passes.
- `uv run pytest services/gateway/tests/test_rbac.py -v` passes including new unblock RBAC cases.
- `PATCH /studies/{alias_id}/unblock` is accessible from `http://localhost:3001` origin (CORS preflight returns `access-control-allow-methods: ..., PATCH`).

---

- [ ] **Unit 5: Dashboard — role decoding in auth-context and Unblock button on study detail**

**Goal:** Expose the JWT `role` claim via `useAuth()` and add a conditionally-rendered Unblock button on the study detail page for admin users when the study is `blocked`.

**Requirements:** R6.

**Dependencies:** Unit 1 (merge conflict resolved), Unit 4 (endpoint exists).

**Files:**
- Modify: `services/dashboard/src/contexts/auth-context.tsx`
- Modify: `services/dashboard/src/app/(protected)/studies/[aliasId]/page.tsx`
- Test: `services/dashboard/src/__tests__/` (add or extend study detail tests if they exist; otherwise note as untested — check for existing test file)

**Approach:**

*`auth-context.tsx`:*
- Add `role: string | null` to `AuthContextValue` interface.
- Add a `role` state variable (`useState<string | null>(null)`).
- In `login(token)`: decode `JSON.parse(atob(token.split('.')[1])).role` and call `setRole(...)`. Wrap in try/catch — malformed JWT payload must not break auth.
- In `useEffect`: if `authToken.get()` is non-null, decode the stored token and set `role`.
- In `logout()`: reset `role` to `null`.
- Expose `role` in the context value.

*`page.tsx`:*
- Destructure `role` from `useAuth()`.
- Add `const canUnblock = study?.status === 'blocked' && role === 'admin'`.
- Add unblock handler: `apiFetch(\`/studies/${aliasId}/unblock\`, { method: 'PATCH' })` → check `res.ok` → call `mutate()`.
- Conditionally render the Unblock button row: `{canUnblock && <button onClick={handleUnblock}>Unblock</button>}`. Use `ShieldX` icon (already in the HEAD import after Unit 1). Show a loading state during the request (follow the restore upload's loading pattern).

**Patterns to follow:**
- `services/dashboard/src/app/(protected)/studies/[aliasId]/page.tsx` — restore conditional render (`{canRestore && ...}`) and `apiFetch` + `mutate()` mutation pattern.
- `services/dashboard/src/contexts/auth-context.tsx` — existing `useState` / `useCallback` / `useEffect` structure.

**Test scenarios:**
- Happy path: `useAuth()` returns `role: 'admin'` when JWT payload contains `"role": "admin"`.
- Happy path: `useAuth()` returns `role: 'readonly'` when JWT payload contains `"role": "readonly"`.
- Happy path: Admin user on a `blocked` study sees the Unblock button.
- Happy path: After clicking Unblock and receiving a 200, the study status refreshes and the button disappears.
- Edge case: `role` is `null` when no token is present → `canUnblock` is false → button not rendered.
- Edge case: Malformed JWT payload (base64 decode fails) → `role` stays `null`, no crash, auth still works.
- Edge case: Readonly user on a `blocked` study → button not rendered at all.
- Edge case: Admin user on an `anonymised` study → button not rendered (status is not blocked).
- Error path: Unblock API returns 409 → surface an error message on the page (follow the existing restore error state pattern).

**Verification:**
- `cd services/dashboard && npm test` passes.
- The Unblock button appears only for `blocked` studies when logged in as `admin`, and is absent when logged in as `readonly` or when the study is in any other status.

---

- [ ] **Unit 6: Update compliance runbook — private tag scope limitation**

**Goal:** Document the private tag scope limitation in the compliance runbook so admins and compliance reviewers understand what the gate does and does not check.

**Requirements:** R7.

**Dependencies:** None (documentation only).

**Files:**
- Modify: `docs/demo/DEMO_RUNBOOK.md`

**Approach:**
- Locate the "Known Limitations" section (Section 7 in the current runbook).
- Add a new entry: "Private tag warnings log hex group IDs only — content not inspected".
- Include: what the gate records (hex group IDs), what it does not inspect (element content / byte length), which vendor groups are high-risk (GE `0x0009`, Siemens `0x0019` / `0x0021`), why non-blocking is correct (false-positive rate), what an admin should do when a high-risk group warning appears (inspect with `dcmdump` before approving forwarding), and that this limitation must be cited in any production compliance attestation.

**Patterns to follow:**
- Existing "Known Limitations" entries in the same file — same format and prose register.

**Test scenarios:**
- Verification only: prose review that all required points from R7 are present.

**Verification:**
- The "Known Limitations" section in `DEMO_RUNBOOK.md` includes: vendor group IDs (`0x0009`, `0x0019`, `0x0021`), the non-blocking rationale, admin guidance to use `dcmdump`, and the compliance attestation caveat.

---

## System-Wide Impact

- **Interaction graph:** Units 2 and 3 modify `packages/shared/shared/validation.py`, which is imported by the forward engine (`forward_engine`) and the anon engine. Both engines must be rebuilt/restarted for the fix to take effect in a running Docker Compose stack. No other services import `validation.py` directly.
- **Error propagation:** The unblock endpoint (Unit 4) enqueues into `ANON_JOBS`. If the anon engine fails on the re-anonymisation attempt, the study will transition through the normal anonymising → anonymised / blocked lifecycle again — no special error path is needed. The forward engine will re-check assurance on the new anonymised output.
- **State lifecycle risks:** The `UPDATE ... WHERE status='blocked'` guard in Unit 4 prevents double-unblocking under concurrent requests (if two concurrent requests race, one gets `UPDATE 0` → 409). **Critical**: the anon engine's periodic stale-scan (`_scan_stale_anonymising`) covers only `status = 'anonymising'` — NOT `received`. A study stuck at `received` with no queue entry (from a failed `rpush`) will wait indefinitely. Unit 4 must compensate: if `rpush` raises, roll the status back to `blocked` with a second UPDATE and return 500. This eliminates the stuck-`received` risk without requiring a distributed transaction.
- **API surface parity:** No existing agent-accessible API changes. The new `PATCH /studies/{alias_id}/unblock` endpoint is additive.
- **Integration coverage:** Unit 4's integration test must verify that after a successful unblock, a job actually appears in `ANON_JOBS` with the correct payload — not just that the HTTP response is correct.
- **Unchanged invariants:** The existing assurance gate behavior for studies with no nested sequences is unchanged — the walk visits top-level elements first, so existing test cases continue to pass.

## Risks & Dependencies

| Risk | Mitigation |
|------|------------|
| `ds.walk()` performance on large studies (200+ SOPs, deeply nested sequences) | Benchmark during Unit 3 implementation. If > 500ms per study inline, move walk to a pre-association thread as noted in deferred questions. |
| `UPDATE` succeeds but `rpush` fails in unblock endpoint | **Stale-scan does NOT cover `received`** — study would wait indefinitely. Mitigated by the compensating rollback in Unit 4: if `rpush` raises, a second UPDATE rolls status back to `blocked` and the endpoint returns 500. |
| Merge conflict resolution breaks existing UI behavior | Verify with `tsc --noEmit` and `npm test` immediately after Unit 1. Do not proceed to Unit 5 until Unit 1 passes. |
| `_VR_DUMMY_VALUES` import cycle (`shared` ← `anon_engine` ← `shared`) | There is no cycle: `shared/validation.py` defines `_VR_DUMMY_VALUES`; `anon_engine/anonymise.py` imports it. `shared` does not import from `anon_engine`. No cycle. |
| JWT decode in `auth-context.tsx` fails on malformed token | Wrap in try/catch; `role` defaults to `null` on failure. Auth remains functional. |

## Documentation / Operational Notes

- After deploying Units 2 and 3: restart `forward-engine` and `anon-engine` containers to pick up the updated shared package. In the Docker Compose stack: `docker compose up -d --build forward-engine anon-engine`.
- The compliance runbook update (Unit 6) is documentation only — no service restart required.
- Unit 4 adds `"PATCH"` to the CORS allowlist: the gateway container must be rebuilt (`docker compose up -d --build gateway`).
- The dashboard container must be rebuilt after Units 1 and 5 (`docker compose up -d --build dashboard`).

## Sources & References

- **Origin document:** [docs/brainstorms/2026-04-14-003-assurance-gate-hardening-requirements.md](docs/brainstorms/2026-04-14-003-assurance-gate-hardening-requirements.md)
- **Original assurance gate requirements:** [docs/brainstorms/2026-04-13-002-routing-assurance-gate-requirements.md](docs/brainstorms/2026-04-13-002-routing-assurance-gate-requirements.md)
- Related code: `packages/shared/shared/validation.py`, `services/anon_engine/anon_engine/anonymise.py`, `services/gateway/app/routers/studies.py`, `services/gateway/app/routers/review.py`, `services/dashboard/src/contexts/auth-context.tsx`, `services/dashboard/src/app/(protected)/studies/[aliasId]/page.tsx`
- Institutional learning: `docs/solutions/integration-issues/redis-to-http-webhooks-refactor-2026-04-02.md`
