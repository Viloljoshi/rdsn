---
date: 2026-04-15
topic: routing-rule-modality-multi-select
---

# Routing Rule — Multi-Select Modality Condition

## Problem Frame

Routing rules currently allow only one modality value per Modality condition. A real-world AI workflow (e.g., "route all chest imaging") typically covers multiple modalities (CT + MR, or CT + PT). Users work around this by creating duplicate rules that differ only in modality — more rules to maintain, higher risk of priority conflicts. The fix is to let a single Modality condition match against a list of modalities with OR semantics, while all other conditions continue to use AND logic.

## Requirements

**Condition data model**
- R1. A Modality condition's `value` field may be a non-empty array of modality strings (e.g., `["CT", "MR"]`) in addition to the existing single-string form (`"CT"`). All other condition tags must continue to use single-string values.
- R2. The backend must accept both forms for Modality without a data migration — existing rules with `value: "CT"` must continue to work unchanged.

**Matching logic**
- R3. When a Modality condition has an array value, a study matches if its modality equals **any** value in the array (OR logic). String comparison is case-insensitive, consistent with current behaviour.
- R4. AND logic across different conditions is unchanged: all conditions in a rule must match for the rule to fire (e.g., `Modality=[CT,MR]` AND `BodyPartExamined=CHEST`).

**RuleBuilder UI**
- R5. When the Modality tag is selected for a condition, the value input renders as a multi-select control showing the standard modality list (CT, MR, PT, US, DX, CR, MG, NM, XA, RF). The user may select one or more modalities.
- R6. Selected modalities are displayed as removable pills/chips inside the control so the user can see all selected values at a glance.
- R7. Submitting a Modality condition with no values selected must produce a validation error ("At least one modality must be selected").
- R8. When editing an existing rule, the multi-select must be pre-populated with the rule's stored modality values (whether stored as a string or array).

**Rule list display**
- R9. In the routing rules table, Modality conditions with multiple values must render as a compact pill per value (e.g., two chips: `Modality=CT` and `Modality=MR`), consistent with the existing single-value pill style.

## Success Criteria

- A rule with `Modality=[CT,MR]` matches a CT study and an MR study but not a US study.
- A rule with `Modality=[CT,MR]` AND `BodyPartExamined=CHEST` matches CT-CHEST and MR-CHEST, but not CT-ABDOMEN.
- An existing rule with `Modality=CT` (single string) continues to match CT studies without any migration.
- The RuleBuilder pre-populates the multi-select correctly when editing a rule saved with either form.

## Scope Boundaries

- Only the Modality tag gets multi-select. Other tags (BodyPartExamined, StudyDescription, etc.) remain free-text single-value inputs.
- Full boolean expression trees (nested AND/OR across arbitrary tags) remain out of scope.
- No database schema migration — conditions are JSONB; both value forms are stored as-is.

## Key Decisions

- **Array-always on submit**: The frontend sends `value: ["CT"]` (single-element array) even when one modality is selected. This removes an ambiguous mixed-type API and simplifies the backend; existing string-form rules are handled by the backwards-compat read path only.
- **Backwards compat via coercion on load**: When the RuleBuilder initialises a condition from an existing rule, if `value` is a string and the tag is `Modality`, it is coerced to `[value]` before populating the multi-select.

## Outstanding Questions

### Deferred to Planning
- [Affects R5][Technical] Best multi-select widget approach: custom pill input built inline (no new dependency) vs. a headless library. Prefer no new dependency given this is a single instance.
- [Affects R3][Needs research] Confirm whether the anon engine's `_rule_matches` receives conditions as Python dicts parsed from JSONB — and that `value` can be a Python `list` when stored as a JSON array — before updating the matching logic.

## Next Steps

→ `/ce:plan` for structured implementation planning
