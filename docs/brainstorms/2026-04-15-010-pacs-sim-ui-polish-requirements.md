---
date: 2026-04-15
topic: pacs-sim-ui-polish
---

# PACS Sim UI Polish — Report Download, Reset Label, Done Checkmark

## Problem Frame

Four small UX gaps were identified in the PACS Simulator demo UI during demo prep:
1. The AI report text cannot be saved — only the raw DICOM SR file can be downloaded.
2. The "Reset demo" button label implies the reset is only cosmetic when it actually clears the whole platform.
3. The "Show all tags" feature is already implemented but not deployed — the running container was built before the feature landed.
4. The "done" checkpoint cells are styled in soft green but lack the visual pop to read as completed at a glance.

## Requirements

**AI Report Download**
- R1. When an AI report has been received (`report_text` is present), a "Download report" button appears in the AI Report section of the study detail panel.
- R2. Clicking "Download report" triggers a browser download of the report text as a `.txt` file named `ai-report.txt`.
- R3. The button is absent when no report text is available.

**Reset Button Label**
- R4. The "Reset demo" toolbar button is renamed to "Reset". No other behavior, styling, or tooltip change.

**All-Tags Panel (Rebuild)**
- R5. The running pacs-simulator container is rebuilt from the current image so the "Show all tags / Hide tags" toggle (already in source) is live. No code change required — this is a deploy action.

**Done Checkpoint Checkmark**
- R6. Checkpoint cells in the "done" state display a solid filled green circle with a white checkmark icon, replacing the current translucent green tint style. The filled circle should be visually distinct from the pending (spinner) and failed (×) states.
- R7. The icon size and column width must remain consistent with the other checkpoint states so the table layout does not shift.

## Success Criteria
- A demo operator can download the AI report text with one click after a study has been AI-analysed.
- The reset button reads "Reset" in all contexts.
- The "Show all tags" toggle is visible and functional on any anonymised study in the live container.
- A study with all four checkpoints done is immediately readable as complete from the table row — no need to expand the detail panel.

## Scope Boundaries
- No changes to the SR Download button (DICOM file download via `/api/scp-results/`) — this already works.
- No backend changes — R1–R4 and R6–R7 are frontend-only; R5 is a Docker rebuild.
- No changes to the report text format — plain text `.txt` only.
- No changes to the pending, failed, or non-done checkpoint states.

## Key Decisions
- Download AI report as `.txt`: keeps it simple and universally openable; no PDF generation needed for demo context.
- Rename label only (not button id or tooltip behaviour): avoids any risk of breaking tests or CSS targeting.
- Filled circle for done: highest visual contrast with minimal CSS; circle + checkmark is a universally understood "complete" metaphor.

## Next Steps
→ `/ce:plan` for structured implementation planning
