---
date: 2026-04-03
topic: status-update-and-processing-animation
---

# Status Updates and Processing Animation

## Problem Frame

Two surfaces fail to reflect real-time study progress:

1. **PACS simulator studies table** does not update after "Send Back →" because it relies exclusively on SSE/webhook events with no polling fallback. Additionally, while a study is `restoring`, the action column shows nothing — the Send Back button disappears and no replacement indicator appears.

2. **Dashboard detail page** (`/studies/[aliasId]`) shows no visual feedback while a study is in `received` state (queued, awaiting the anon engine). The `received` badge is static gray with no animation, so users see no sign the pipeline is working until the status jumps to `anonymising`.

## Requirements

**PACS Simulator — Studies Table**

- R1. The studies table must poll the gateway every 5 seconds as a fallback, independent of SSE events. This ensures status always catches up even if the webhook URL is misconfigured or an event is missed.
- R2. When a study's status is `restoring` (between Send Back click and final `restored` confirmation), the action column must show a visible "Restoring…" indicator (disabled button or spinner text) instead of going blank.

**Dashboard Detail Page**

- R3. The `received` status must be treated as an in-progress/transient state with visual animation, matching the existing treatment of `anonymising` and `restoring`. Concretely:
  - `StatusBadge`: `received` should pulse (`animate-pulse`) and show the spinner dot.
  - `PipelineProgress`: `received` should show a spinning indicator on its step circle, not just a static number.
- R4. No change to poll frequency needed — the existing 3 s `refreshInterval` on the detail page is sufficient once the animation is correct.

## Success Criteria

- After clicking "Send Back →" in the PACS simulator, the studies table transitions through `restoring` → `restored` within ~5 s of the backend completing the restore, even without a working webhook.
- While a study is restoring, the action column always shows a visible "Restoring…" state — the button never just disappears.
- On the dashboard detail page, a newly uploaded study immediately shows animation on the `received` step, giving users visual confirmation the pipeline has started.

## Scope Boundaries

- No changes to the SSE or webhook delivery mechanism — polling is the fallback, not a replacement.
- No changes to the studies list page (`/studies`) — it already polls every 5 s.
- No changes to polling frequency on the detail page.
- No new backend endpoints required.

## Key Decisions

- **Poll interval for PACS sim: 5 s** — matches the dashboard list page; low enough to feel responsive, low enough to avoid hammering the gateway.
- **`received` is in-progress**: The anon engine picks it up quickly, so `received` is always transient. Animating it is correct and low carrying cost.

## Next Steps

→ Proceed directly to work — scope is narrow, all four requirements are concrete, no unknowns remain.
