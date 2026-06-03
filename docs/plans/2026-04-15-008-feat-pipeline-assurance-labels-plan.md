---
title: "feat: Pipeline assurance labels and ai_result_* step coverage"
type: feat
status: completed
date: 2026-04-15
origin: docs/brainstorms/2026-04-15-014-pipeline-status-assurance-labels-requirements.md
---

# feat: Pipeline Assurance Labels and ai_result_* Step Coverage

## Overview

Two display-only fixes to the `PipelineProgress` component and study detail page:

1. For AI routing studies, rename the hardcoded prefix step labels "Anonymising" / "Anonymised" to "Assuring" / "Assured" to match the product's assurance branding.
2. Studies that reach `ai_result_received`, `ai_result_available`, `ai_result_delivered`, or `ai_result_failed` currently fall through to `StandardPipelineProgress`, which renders all six pipeline steps as unstarted (currentIdx = -1). These statuses must render the AI pipeline with all steps shown as complete.
3. The study detail page subtitle conditionally reflects "assurance workflow" vs "DICOM processing workflow".

No backend or DB changes. Dashboard image rebuild required to serve the new code.

## Problem Frame

The `PipelineProgress` component in `services/dashboard/src/components/PipelineProgress.tsx` has two rendering modes: standard (linear anonymisation path) and AI routing (assurance branch). The AI routing view hardcodes "Anonymising" and "Anonymised" as its first-row step labels even though the product frame is "Assurance." Additionally, four AI-result statuses (`ai_result_*`) are absent from `AI_ROUTING_STATUSES`, causing `PipelineProgress` to dispatch to `StandardPipelineProgress` and display an empty tracker for those studies.

(see origin: docs/brainstorms/2026-04-15-014-pipeline-status-assurance-labels-requirements.md)

## Requirements Trace

- R1. AI routing studies show "Assuring" (in-progress) and "Assured" (complete) prefix labels.
- R2. Standard pipeline studies continue to show "Anonymising" / "Anonymised" unchanged.
- R3. Study detail page subtitle reads "End-to-end assurance workflow" for AI routing studies.
- R4. `ai_result_*` statuses render the AI pipeline view.
- R5. All AI branch steps appear complete for `ai_result_*` statuses.
- R6. `ai_result_failed` terminal state renders the same as the other `ai_result_*` statuses (all steps complete — the failure is in PACS delivery, not in the assurance pipeline itself, and is already communicated in the AI Results card below).

## Scope Boundaries

- No changes to `StatusBadge` label text.
- No changes to `ForwardingStatus` or the AI Results card.
- No backend changes; no DB changes.
- No new npm dependencies.
- R6 decision: `ai_result_failed` is a PACS delivery failure, not a pipeline failure — the assurance pipeline ran fully. All steps complete is correct. The detailed failure state is surfaced by the AI Results card already on the page.

## Context & Research

### Relevant Code and Patterns

- `services/dashboard/src/components/PipelineProgress.tsx` — component to modify; contains `AI_ROUTING_STATUSES`, `AI_STEP_ORDER`, `AiPipelineProgress` with hardcoded prefix labels array, and `StandardPipelineProgress`.
- `services/dashboard/src/__tests__/PipelineProgress.test.tsx` — existing test file; uses `render`, `screen`, `getByTestId`, and `STUCK_THRESHOLD_SECONDS` export. Tests use `data-testid` attributes for assertions.
- `services/dashboard/src/app/(protected)/studies/[aliasId]/page.tsx` — subtitle is hardcoded at line ~360. Study status is available as `study.status`. `AI_RESULT_STATUSES` set is already defined on the page; the same set of statuses that determines the subtitle can be derived from `AI_ROUTING_STATUSES`-membership or a new computed boolean.

### Institutional Learnings

No matching docs/solutions entries. Patterns are fully self-contained within the dashboard.

## Key Technical Decisions

- **Extend `AI_ROUTING_STATUSES` rather than a separate set:** The routing decision (`isAiRouting = AI_ROUTING_STATUSES.has(status)`) already controls which pipeline view is rendered. Adding `ai_result_*` to this set is the single-change fix — no parallel conditional needed.
- **Map `ai_result_*` to step index 6 in `AI_STEP_ORDER`:** `AI_STEPS` has indices 0–5. An `AI_STEP_ORDER` value of 6 means every step satisfies `idx < currentIdx`, so all steps render as complete. This cleanly avoids any special-case branching inside `AiPipelineProgress`.
- **"Assuring" / "Assured" terminology:** Present-participle / past-tense mirrors the existing "Anonymising" / "Anonymised" pattern and reads naturally as step states. The "Received" prefix step is unchanged.
- **Subtitle derived from the same `AI_ROUTING_STATUSES` membership:** Keeps the condition co-located with the routing logic rather than duplicating the set on the page.

## Open Questions

### Resolved During Planning

- **Should `ai_result_failed` show an error step?** No — the failure is in PACS delivery, not in the assurance pipeline. The assurance pipeline completed successfully for all `ai_result_*` statuses. Error state is already shown in the AI Results card. All steps complete is correct.
- **Should the `Received` prefix step also be renamed?** No — "Received" is neutral and accurate in both contexts.

### Deferred to Implementation

- None.

## Implementation Units

- [ ] **Unit 1: PipelineProgress — assurance labels and ai_result_* routing**

  **Goal:** Rename "Anonymising"/"Anonymised" prefix labels in `AiPipelineProgress` to "Assuring"/"Assured"; add `ai_result_*` statuses to `AI_ROUTING_STATUSES`; add `ai_result_*` to `AI_STEP_ORDER` mapped to index 6 (all steps complete).

  **Requirements:** R1, R2, R4, R5, R6

  **Dependencies:** None

  **Files:**
  - Modify: `services/dashboard/src/components/PipelineProgress.tsx`
  - Test: `services/dashboard/src/__tests__/PipelineProgress.test.tsx`

  **Approach:**
  - In `AI_ROUTING_STATUSES`, add the four `ai_result_*` values alongside the existing entries.
  - In `AI_STEP_ORDER`, add entries for `ai_result_received`, `ai_result_available`, `ai_result_delivered`, and `ai_result_failed`, each mapped to `6`.
  - In `AiPipelineProgress`, change the hardcoded label array from `['Received', 'Anonymising', 'Anonymised']` to `['Received', 'Assuring', 'Assured']`.
  - No other logic changes required — the step rendering loop already handles `isComplete = idx < currentIdx`, which evaluates to true for all six steps when `currentIdx = 6`.

  **Patterns to follow:**
  - `AI_ROUTING_STATUSES` and `AI_STEP_ORDER` constant shapes in `PipelineProgress.tsx`.
  - Existing test structure in `PipelineProgress.test.tsx` — `render` / `screen.getByText` / `data-testid` assertions.

  **Test scenarios:**
  - Happy path: `status="pending_review"` → renders `data-testid="ai-pipeline-progress"` and prefix shows text "Assuring" (not "Anonymising") and "Assured" (not "Anonymised").
  - Happy path: `status="forwarding"` → renders AI pipeline with "Assuring" and "Assured" as prefix labels.
  - Happy path: `status="ai_result_received"` → renders `data-testid="ai-pipeline-progress"` (not the 6-step standard pipeline).
  - Happy path: `status="ai_result_received"` → all 6 AI step circles (`step-ai-pending_review` … `step-ai-ai_completed`) are present and visually complete (check the presence of the AI progress element, not the 6-step tracker).
  - Happy path: `status="ai_result_delivered"` → same as above.
  - Happy path: `status="ai_result_failed"` → renders AI pipeline, all steps complete (no `data-testid="failed-label"` since it's not a `forwarding_failed` state).
  - Regression: `status="anonymising"` (standard path) → still shows text "Anonymising" (standard pipeline unchanged).
  - Regression: `status="anonymised"` → still shows text "Anonymised".
  - Edge case: `status="forwarding_failed"` → still renders AI pipeline with error state (existing behavior unchanged).

  **Verification:**
  - `cd services/dashboard && npm test -- --testPathPattern=PipelineProgress` passes with new and existing tests green.
  - Rendering `status="ai_result_received"` produces the AI pipeline view, not a blank 6-step tracker.
  - Rendering any AI routing status shows "Assuring"/"Assured" as prefix labels.
  - Rendering `status="anonymising"` still shows "Anonymising".

---

- [ ] **Unit 2: Study detail page — conditional pipeline subtitle**

  **Goal:** Show "End-to-end assurance workflow" subtitle in the Pipeline Status card when the study is in the AI routing branch; keep "End-to-end DICOM processing workflow" for standard studies.

  **Requirements:** R3

  **Dependencies:** Unit 1 (the extended `AI_ROUTING_STATUSES` in `PipelineProgress.tsx` can be imported, or a local boolean derived from the same status set)

  **Files:**
  - Modify: `services/dashboard/src/app/(protected)/studies/[aliasId]/page.tsx`

  **Approach:**
  - Import `AI_ROUTING_STATUSES` from `PipelineProgress` (it is already exported alongside `STUCK_THRESHOLD_SECONDS`, or add it to the export list). Alternatively derive `isAssuranceStudy` inline using the same status set to avoid a cross-layer import. Either approach is fine; consistency with the existing `AI_RESULT_STATUSES` set already on the page is the priority.
  - Replace the hardcoded subtitle string with a conditional: if `study.status` is in the AI routing set, render "End-to-end assurance workflow"; otherwise "End-to-end DICOM processing workflow".

  **Patterns to follow:**
  - `AI_RESULT_STATUSES` set already defined on the page (`page.tsx` lines ~170–179) as the pattern for status-driven conditional rendering.

  **Test scenarios:**
  - This is a conditional string swap with no logic beyond a Set membership check. No dedicated test needed; the subtitle change is verified manually via the dashboard. If a page-level test file exists, a snapshot test would cover it; otherwise visual confirmation is sufficient.

  **Verification:**
  - Study in `pending_review` status → Pipeline Status card subtitle reads "End-to-end assurance workflow".
  - Study in `ai_result_delivered` status → subtitle reads "End-to-end assurance workflow".
  - Study in `anonymising` status → subtitle reads "End-to-end DICOM processing workflow".

## System-Wide Impact

- **Interaction graph:** Pure display component change. No callbacks, middleware, or events are triggered. `PipelineProgress` is a leaf render component with no side effects.
- **Error propagation:** Not applicable — no async operations.
- **State lifecycle risks:** None — the component is fully derived from the `status` prop; no local mutable state introduced.
- **API surface parity:** `StatusBadge` still shows the raw status string unchanged (explicitly out of scope). No other component derives labels from `AI_ROUTING_STATUSES` in a way that would break.
- **Unchanged invariants:** The standard pipeline (non-AI studies) is unaffected. The `STUCK_THRESHOLD_SECONDS` export and delayed-label behavior are unaffected. The `ForwardingStatus` and AI Results card sections are unaffected.

## Risks & Dependencies

| Risk | Mitigation |
|------|------------|
| Dashboard image not rebuilt — new labels not served | Run `docker compose build dashboard && docker compose up -d dashboard` after implementation |
| Existing tests assert on "Anonymising" in an AI routing context | Read existing tests before changing; update any that assert the old label in AI routing contexts |

## Sources & References

- **Origin document:** [docs/brainstorms/2026-04-15-014-pipeline-status-assurance-labels-requirements.md](docs/brainstorms/2026-04-15-014-pipeline-status-assurance-labels-requirements.md)
- Component: `services/dashboard/src/components/PipelineProgress.tsx`
- Tests: `services/dashboard/src/__tests__/PipelineProgress.test.tsx`
- Page: `services/dashboard/src/app/(protected)/studies/[aliasId]/page.tsx`
- Status enum: `packages/shared/shared/study_status.py`
