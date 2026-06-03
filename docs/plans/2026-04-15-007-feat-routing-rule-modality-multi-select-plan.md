---
title: "feat: Routing Rule — Multi-Select Modality Condition"
type: feat
status: completed
date: 2026-04-15
origin: docs/brainstorms/2026-04-15-013-routing-rule-modality-multi-select-requirements.md
---

# feat: Routing Rule — Multi-Select Modality Condition

## Overview

Extends the routing rule condition model so that Modality conditions can match against a list of modalities with OR semantics. All other conditions (BodyPartExamined, StudyDescription, etc.) keep their existing single-string AND behaviour. Touches four layers: backend validation (gateway), matching logic (anon engine), the RuleBuilder form (dashboard), and the routing rules table display (dashboard).

## Problem Frame

A single routing rule can currently only match one modality value at a time. Clinical AI workflows (e.g., "route all chest imaging") typically cover multiple modalities. Users workaround by creating duplicate rules that differ only in modality, increasing maintenance overhead and priority conflict risk. (see origin: `docs/brainstorms/2026-04-15-013-routing-rule-modality-multi-select-requirements.md`)

## Requirements Trace

- R1. Modality condition `value` may be a non-empty array (`["CT","MR"]`) or the existing single-string form (`"CT"`).
- R2. Existing rules with `value: "CT"` must continue to work without migration.
- R3. Array Modality condition matches if study modality equals **any** listed value (OR, case-insensitive).
- R4. AND logic across different condition tags is unchanged.
- R5. RuleBuilder renders a multi-select pill toggle for Modality conditions; all other tags keep free-text input.
- R6. Selected modalities display as removable pills.
- R7. Submitting a Modality condition with no values selected triggers a validation error.
- R8. Editing an existing rule pre-populates the multi-select (coerces string → array for legacy rules).
- R9. Routing rules table renders one pill per modality value for multi-value Modality conditions.

## Scope Boundaries

- Only Modality gets multi-select. Other tags keep single-string free-text inputs.
- No full boolean expression tree (nested AND/OR across arbitrary tags).
- No database schema migration — conditions column is JSONB; both value forms are stored as-is.
- No new npm dependency — the multi-select is a custom inline pill toggle.

## Context & Research

### Relevant Code and Patterns

- `services/dashboard/src/components/RuleBuilder.tsx` — contains `RuleCondition`, `RulePayload`, `CONDITION_TAGS`, `MODALITY_SUGGESTIONS`, and the per-condition row render. Currently renders a `<select>` for Modality value; free-text `<input>` for all others.
- `services/dashboard/src/app/(protected)/ai-routing/routing-rules/page.tsx` — `RoutingRule` interface, condition pill render at line ~291. Currently renders `{c.tag}={c.value}` as a single pill.
- `services/gateway/app/routers/routing_rules.py` — `_validate_conditions` at line ~121. Validates that each condition has `tag` and `value` keys; `tag` must be in `_VALID_CONDITION_TAGS`. Currently no type check on `value`.
- `services/anon_engine/anon_engine/main.py` — `_rule_matches` at line ~171. Iterates conditions, does `str(actual).upper() != str(expected).upper()` for each. `conditions` come from asyncpg JSONB deserialization — arrays arrive as Python `list`.

### Institutional Learnings

- No matching entry in `docs/solutions/`.
- The original requirements doc (`2026-04-11-001`) explicitly carried R6: "store conditions as structured data so they can be extended with OR logic in future versions" — this is the planned extension.

### External References

- None required — all patterns are established in-repo.

## Key Technical Decisions

- **Always-array on submit for Modality**: The frontend always sends `["CT"]` even for single selection. This removes the mixed-type API path going forward. The string-form read path (`"CT"`) is backwards-compat input only — the gateway and anon engine accept it, but the UI never produces it for new or edited rules.

- **Inline pill toggle, no library**: Modality multi-select rendered as a row of clickable pill buttons (toggle on/off). Each pill shows a modality code; active ones are highlighted indigo. This matches the existing dark-theme style without introducing react-select or headless-ui. Single-instance component; the cost of a library outweighs the benefit.

- **Backend: `value` is `str | list[str]` for Modality, `str` only for other tags**: `_validate_conditions` checks: if `tag == "Modality"` and `isinstance(value, list)`, enforce non-empty and all-strings. If `tag == "Modality"` and `isinstance(value, str)`, accept (backwards compat). Other tags: `value` must be `str`.

- **Anon engine: `isinstance(value, list)` guard in `_rule_matches`**: asyncpg deserializes JSONB arrays to Python `list` natively. No manual parsing needed. When `value` is a list, `actual.upper() in {v.upper() for v in value}`. When string, keep `str(actual).upper() != str(expected).upper()`.

- **Coerce-on-load in RuleBuilder**: When populating from an existing rule, if `condition.tag === "Modality"` and `condition.value` is a string, convert to `[condition.value]`. This keeps the rest of the component logic uniform (`value` for Modality is always an array internally).

## Open Questions

### Resolved During Planning

- **Does asyncpg deserialize JSONB arrays as Python lists?** Yes — asyncpg decodes JSONB automatically; arrays become `list`, strings stay `str`. Confirmed by reading `_rule_matches` and how `conditions` are fetched.
- **Does the JSONB column need alteration?** No — PostgreSQL JSONB stores any valid JSON. The column already holds arbitrary condition objects; switching from `{"value":"CT"}` to `{"value":["CT","MR"]}` needs no DDL change.

### Deferred to Implementation

- Exact class names for active/inactive pill button states in Tailwind — implementer should mirror the existing `ring-1 ring-indigo-500/60` focus style from `inputCls` in RuleBuilder.
- Whether `test_routing_rules.py` already tests condition validation; if so, extend existing parametrized test, else add a new one.

## High-Level Technical Design

> *This illustrates the intended approach and is directional guidance for review, not implementation specification. The implementing agent should treat it as context, not code to reproduce.*

**Condition value type contract (across layers):**

```
DB (JSONB) stored value:
  Modality — legacy: "CT"  |  new: ["CT", "MR"]
  Other tags — always: "CHEST"

Gateway validation (_validate_conditions):
  tag == "Modality":
    value is str  → accept (legacy)
    value is list → must be non-empty, all items must be str
  tag != "Modality":
    value must be str

Anon engine matching (_rule_matches):
  value is list → actual.upper() in {v.upper() for v in value}   # OR
  value is str  → actual.upper() == value.upper()                  # existing

Frontend (RuleBuilder internal state):
  Modality condition → value is always string[]  (coerce on load if needed)
  Other tags         → value is string

Frontend (API payload submitted):
  Modality → value: ["CT", "MR"]  (always array, even single selection)
  Others   → value: "CHEST"
```

**RuleBuilder Modality field — pill toggle layout:**

```
[CT] [MR] [PT] [US] [DX] [CR] [MG] [NM] [XA] [RF]
 ↑ active pills highlighted indigo; click to toggle
```

Selected pills also appear as removable chips (×) in a summary strip above the toggle row if 3+ are selected, or inline within the row for 1–2 selections.

## Implementation Units

- [ ] **Unit 1: Gateway — extend condition validation for Modality array values**

**Goal:** `_validate_conditions` accepts `value: str | list[str]` for Modality, requires `str` for all other tags, returns a clear error message for empty arrays or non-string list items.

**Requirements:** R1, R2

**Dependencies:** None

**Files:**
- Modify: `services/gateway/app/routers/routing_rules.py` — `_validate_conditions` function
- Test: `services/gateway/tests/test_routing_rules.py`

**Approach:**
- In `_validate_conditions`, when `c["tag"] == "Modality"`: allow `value` to be `str` (legacy) or a non-empty `list` where every element is a non-empty `str`. Return descriptive errors for empty list, non-string elements, or empty-string elements.
- For all other tags: require `value` to be a non-empty `str` (existing constraint made explicit).
- No change to `RuleCreate` or `RulePatch` Pydantic models — `conditions: list` accepts any structure; validation is done in `_validate_conditions`.

**Patterns to follow:**
- Existing `_validate_conditions` for/loop structure and error message format (`f"conditions[{i}]..."`)

**Test scenarios:**
- Happy path: `{"tag": "Modality", "value": ["CT", "MR"]}` → validates successfully
- Happy path: `{"tag": "Modality", "value": "CT"}` → validates successfully (backwards compat)
- Happy path: `{"tag": "Modality", "value": ["CT"]}` single-element array → validates successfully
- Edge case: `{"tag": "Modality", "value": []}` empty array → returns error message mentioning empty list
- Edge case: `{"tag": "Modality", "value": ["CT", 123]}` non-string element → returns error
- Edge case: `{"tag": "BodyPartExamined", "value": ["CHEST", "ABDOMEN"]}` array on non-Modality tag → returns error (string required)
- Error path: `{"tag": "Modality", "value": None}` → returns error

**Verification:**
- `uv run pytest services/gateway -v -k "condition"` covers all new scenarios and no existing tests regress.

---

- [ ] **Unit 2: Anon engine — OR matching for array Modality values**

**Goal:** `_rule_matches` handles `value: list` as OR logic (case-insensitive), keeping existing string comparison for all other cases.

**Requirements:** R2, R3, R4

**Dependencies:** None (can run in parallel with Unit 1)

**Files:**
- Modify: `services/anon_engine/anon_engine/main.py` — `_rule_matches` function
- Test: `services/anon_engine/tests/test_routing.py`

**Approach:**
- In `_rule_matches`, after extracting `expected = condition.get("value")`, check `isinstance(expected, list)`. If so, `return False` when `actual is None`; otherwise check `actual.upper() in {v.upper() for v in expected if isinstance(v, str)}`. Fall through to existing string comparison when `expected` is a string.
- asyncpg delivers JSONB arrays as Python `list` natively — no manual JSON parsing.
- AND-across-conditions logic in the outer `for condition in conditions` loop is untouched.

**Patterns to follow:**
- Existing `_rule_matches` loop structure and `str(actual).upper() != str(expected).upper()` pattern

**Test scenarios:**
- Happy path: rule `{"tag":"Modality","value":["CT","MR"]}`, study `Modality=CT` → matches
- Happy path: rule `{"tag":"Modality","value":["CT","MR"]}`, study `Modality=MR` → matches
- Happy path: rule `{"tag":"Modality","value":["CT","MR"]}`, study `Modality=US` → no match
- Happy path: rule `{"tag":"Modality","value":"CT"}` (legacy string), study `Modality=CT` → matches (unchanged)
- Happy path: AND rule `[{"tag":"Modality","value":["CT","MR"]},{"tag":"BodyPartExamined","value":"CHEST"}]`, study `CT+CHEST` → matches
- Edge case: AND rule above, study `CT+ABDOMEN` → no match (BodyPartExamined fails)
- Edge case: AND rule above, study `US+CHEST` → no match (Modality fails)
- Edge case: rule `{"tag":"Modality","value":["ct","mr"]}` (lowercase), study `Modality=CT` → matches (case-insensitive)
- Edge case: rule `{"tag":"Modality","value":["CT"]}` single-element array, study `CT` → matches
- Edge case: empty conditions `[]` → matches any study (existing catch-all behaviour preserved)

**Verification:**
- `uv run pytest services/anon_engine -v -k "routing"` all pass, no regressions in existing routing tests.

---

- [ ] **Unit 3: RuleBuilder — multi-select pill toggle for Modality conditions**

**Goal:** Replace the Modality single `<select>` with an inline pill toggle group. Update `RuleCondition` and `RulePayload` types. Add load-time coercion for legacy string values and validation for empty selection.

**Requirements:** R5, R6, R7, R8

**Dependencies:** Unit 1 (type contract clear before UI submit shape is finalised)

**Files:**
- Modify: `services/dashboard/src/components/RuleBuilder.tsx`
- Test: `services/dashboard/src/__tests__/RuleBuilder.test.tsx`

**Approach:**
- `RuleCondition.value` type becomes `string | string[]`. Modality conditions always use `string[]` internally.
- `MODALITY_SUGGESTIONS` list is unchanged (`['CT','MR','PT','US','DX','CR','MG','NM','XA','RF']`).
- When `cond.tag === 'Modality'`: render a pill toggle row. Each pill is a `<button type="button">` toggling presence of the modality code in the `value` array. Active pills: indigo background + ring. Inactive pills: slate background.
- On load from `initial.conditions`: if `value` is a string and tag is `'Modality'`, coerce to `[value]`.
- `updateCondition` for Modality field must accept `string[]` (toggling array membership); for other tags it remains a string update.
- Validation in `handleSubmit`: replace `!c.value.trim()` check (which would break on arrays) with: if `c.tag === 'Modality'`, check `(c.value as string[]).length === 0`; else check `!(c.value as string).trim()`.
- Submit shape: Modality conditions are always sent as `value: string[]`; other tags as `value: string`.

**Patterns to follow:**
- Existing pill/badge styling from `routing-rules/page.tsx` (`rounded-md bg-white/[0.05] px-2 py-0.5 text-[11px] font-mono`)
- Existing toggle pattern: `enabled` switch in RuleBuilder for button-as-toggle semantics
- `inputCls` and `selectCls` styling constants for border/focus ring consistency

**Test scenarios:**
- Happy path: rendering a new condition with `tag=Modality` shows pill buttons for all 10 modality codes
- Happy path: clicking CT pill selects it (highlighted); clicking again deselects it
- Happy path: clicking CT then MR produces `value: ["CT","MR"]` in the submitted payload
- Happy path: loading an existing condition `{tag:"Modality", value:"CT"}` pre-selects CT pill (coerce on load)
- Happy path: loading an existing condition `{tag:"Modality", value:["CT","MR"]}` pre-selects CT and MR pills
- Happy path: non-Modality condition still renders free-text input
- Edge case: submitting a Modality condition with no pills selected shows "All conditions must have a value" error (or modality-specific message)
- Edge case: selecting all 10 modalities and submitting — payload contains array of 10 strings
- Error path: form submit blocked when Modality value array is empty

**Verification:**
- `cd services/dashboard && npm test` passes, including new RuleBuilder test scenarios.
- In the running dashboard, adding a rule with Modality=CT,MR and submitting produces `conditions:[{tag:"Modality",value:["CT","MR"]}]` in the network request.

---

- [ ] **Unit 4: Routing rules table — display multi-value Modality conditions**

**Goal:** Update the conditions cell in the routing rules table to render one pill per value when a condition's `value` is an array.

**Requirements:** R9

**Dependencies:** Unit 3 (type contract, since `RoutingRule` interface is updated here)

**Files:**
- Modify: `services/dashboard/src/app/(protected)/ai-routing/routing-rules/page.tsx`

**Approach:**
- Update `RoutingRule.conditions` type from `{ tag: string; value: string }[]` to `{ tag: string; value: string | string[] }[]`.
- In the conditions cell render (currently `{c.tag}={c.value}`), check `Array.isArray(c.value)`. If array, render one pill per element with label `{c.tag}={v}`. If string, keep existing single pill. Use the same `rounded-md bg-white/[0.05] px-2 py-0.5 text-[11px] font-mono` class.
- No test file change needed — the table is a pure display component derived from fetched data; the new rendering path is exercised by creating/editing a rule with multiple modalities and confirming the list view.

**Patterns to follow:**
- Existing condition pill render at `routing-rules/page.tsx` line ~291
- `Array.isArray` for runtime type narrowing (consistent with TypeScript strict mode)

**Test scenarios:**
- Happy path: a rule with `conditions:[{tag:"Modality",value:["CT","MR"]}]` shows two pills `Modality=CT` and `Modality=MR`
- Happy path: a rule with `conditions:[{tag:"Modality",value:"CT"}]` (legacy string) shows one pill `Modality=CT`
- Happy path: a rule with `conditions:[{tag:"Modality",value:["CT","MR"]},{tag:"BodyPartExamined",value:"CHEST"}]` shows three pills

**Verification:**
- After rebuilding the dashboard image, creating a rule with `Modality=[CT,MR]` and viewing the rules list shows two separate modality pills in the Conditions column.

## System-Wide Impact

- **Interaction graph:** The condition format change flows from dashboard → gateway API → DB (JSONB) → anon engine. No other service reads `conditions` directly.
- **Error propagation:** Malformed array conditions (empty list, non-string items) are rejected at the gateway validation layer before DB write; the anon engine never sees them. Legacy string conditions still reach `_rule_matches` unchanged.
- **State lifecycle risks:** None — conditions are stored as opaque JSONB; no index or FK constraint depends on the value field shape.
- **API surface parity:** The gateway `POST /routing-rules` and `PATCH /routing-rules/{id}` both call `_validate_conditions`; both are covered by Unit 1.
- **Integration coverage:** Unit 2 test scenarios must cover the full AND+OR combination (`Modality=[CT,MR]` AND `BodyPartExamined=CHEST`) to prove end-to-end matching is correct — unit tests on `_rule_matches` alone are sufficient for this.
- **Unchanged invariants:** Priority ordering, destination assignment, profile resolution, assurance gate, and result-return logic are untouched.

## Risks & Dependencies

| Risk | Mitigation |
|------|------------|
| Legacy rules with `value:"CT"` string break in anon engine | `isinstance(expected, list)` guard preserves existing string comparison path |
| Frontend submits empty array for Modality condition | Client-side validation in `handleSubmit` blocks submission; gateway `_validate_conditions` rejects empty array as second line |
| `RoutingRule.conditions` type mismatch between page and RuleBuilder | Both updated in Units 3 & 4; TypeScript will flag any missed call sites at build time |
| Dashboard image rebuild required for changes to take effect | All dashboard changes are in-image; `docker compose build dashboard && docker compose up -d dashboard` required after landing Units 3 & 4 |

## Sources & References

- **Origin document:** [docs/brainstorms/2026-04-15-013-routing-rule-modality-multi-select-requirements.md](docs/brainstorms/2026-04-15-013-routing-rule-modality-multi-select-requirements.md)
- Related code: `services/dashboard/src/components/RuleBuilder.tsx`, `services/gateway/app/routers/routing_rules.py`, `services/anon_engine/anon_engine/main.py`
- Prior routing requirements: `docs/brainstorms/2026-04-11-001-enterprise-ai-routing-platform-requirements.md` (R6 anticipated this extension)
