---
date: 2026-04-15
topic: pipeline-status-assurance-labels
---

# Pipeline Status: Assurance Labels & AI Result Step Coverage

## Problem Frame

The study detail page (`/studies/:aliasId`) shows a `PipelineProgress` component that
displays "Anonymising" and "Anonymised" as step labels even when the study is going
through the AI routing (Assurance) workflow. This is a branding/semantic mismatch —
the assurance workflow's core value is that the platform *assures* anonymisation before
forwarding to an AI vendor, so the step labels should reflect that.

A second gap: studies in `ai_result_received`, `ai_result_available`, `ai_result_delivered`,
and `ai_result_failed` statuses fall through to `StandardPipelineProgress`, which renders
all six steps as unstarted because none of these status strings are keys in `STEP_ORDER`.
The pipeline tracker goes blank for these studies after the AI vendor returns results.

## Requirements

**Assurance Label Rename (AI routing studies only)**
- R1. For studies in the AI routing pipeline, the pipeline prefix step labels must read "Assuring" (in-progress) and "Assured" (complete) in place of "Anonymising" and "Anonymised".
- R2. The standard pipeline (non-AI studies) must continue to show "Anonymising" and "Anonymised" unchanged.
- R3. The pipeline section subtitle on the study detail page ("End-to-end DICOM processing workflow") must update to "End-to-end assurance workflow" when the study is in the AI routing branch.

**AI Result Status Pipeline Coverage**
- R4. Studies in `ai_result_received`, `ai_result_available`, `ai_result_delivered`, and `ai_result_failed` statuses must render the AI pipeline view (not the standard pipeline), with all prefix steps (Received, Assuring, Assured) shown as complete.
- R5. Within the AI branch steps, all steps up to and including "Complete" (ai_completed equivalent) must appear complete for `ai_result_*` statuses, reflecting that the full assurance + forwarding cycle is done.
- R6. `ai_result_failed` must show the final AI branch step in an error/failed visual state; `ai_result_delivered` must show all steps fully complete.

## Success Criteria

- A study in `pending_review` or later AI routing status shows "Assuring" and "Assured" as prefix step labels, not "Anonymising" / "Anonymised".
- A study in `ai_result_received` status shows the AI pipeline tracker fully progressed (not blank or all-unstarted).
- Studies going through the standard restore path still show "Anonymising" / "Anonymised".
- Existing `PipelineProgress` tests pass; new tests cover the renamed labels and `ai_result_*` rendering.

## Scope Boundaries

- Database status values are not changed — only display labels in the frontend.
- `StatusBadge` component label text is not changed in this scope (separate concern).
- The `ForwardingStatus` and AI Results card sections are not changed.
- No backend changes required.

## Key Decisions

- **"Assuring" / "Assured" as the renamed labels**: Present-participle and past-tense forms match the existing pattern ("Anonymising" / "Anonymised") and read naturally as step states.
- **AI routing detection drives both changes**: The same `AI_ROUTING_STATUSES` check already used in `PipelineProgress` is extended to also cover `ai_result_*` statuses for routing the pipeline view choice.

## Next Steps

→ `/ce:plan` for structured implementation planning
