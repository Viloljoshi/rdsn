---
title: "feat: PACS Sim UI polish — report download, reset label, done checkmark, image rebuild"
type: feat
status: completed
date: 2026-04-15
origin: docs/brainstorms/2026-04-15-010-pacs-sim-ui-polish-requirements.md
---

# feat: PACS Sim UI polish — report download, reset label, done checkmark, image rebuild

## Overview

Four small UX improvements to the PACS Simulator demo UI: (1) a "Download report" button for the AI report text, (2) renaming the "Reset demo" toolbar button to "Reset", (3) upgrading the done-checkpoint cell from a soft green tint to a bold filled green circle, and (4) rebuilding the Docker image so the "Show all tags" toggle (already in source) is live.

## Problem Frame

Demo operators identified four UX gaps during prep: the AI report text has no download path; the reset button implies a cosmetic-only action; done checkpoints lack visual pop at a glance; the "Show all tags" feature is in source but not deployed because the container was built before the feature landed. (see origin: docs/brainstorms/2026-04-15-010-pacs-sim-ui-polish-requirements.md)

## Requirements Trace

- R1–R3. "Download report" button in AI Report section; downloads `report_text` as `ai-report.txt`; absent when no report.
- R4. "Reset demo" button text → "Reset". Label only; id, styling, and behavior unchanged.
- R5. pacs-simulator Docker image rebuilt from current source so `Show all tags` toggle is live.
- R6–R7. Done checkpoint cell: solid filled green circle with white checkmark. Column width and other states unchanged.

## Scope Boundaries

- No backend changes — R1–R4 and R6–R7 are `index.html`-only; R5 is a Docker rebuild.
- No changes to the SR Download button, Download anonymised button, or any non-done checkpoint state.
- Report text downloaded as `.txt` only — no PDF, no Markdown.

## Context & Research

### Relevant Code and Patterns

- **`renderReportSection(s)`** (`index.html` ~line 1020): builds the AI Report panel. Currently has a `downloadSr` anchor (uses `href=...` + `download` attribute) inside a `detail-section-actions` div that only renders when `downloadSr` is truthy. The new "Download report" button lives alongside it.
- **Data URI download pattern**: no existing `Blob`/`createObjectURL` in the file. The SR download uses a server-side URL. For a client-side text download, a `data:text/plain;charset=utf-8,${encodeURIComponent(s.report_text)}` href with `download="ai-report.txt"` is idiomatic and consistent with the anchor-based download pattern already in use — no JS click handler needed.
- **`btn-reset-demo`** (`index.html` ~line 514–517): `<button class="btn btn-ghost" id="btn-reset-demo">…Reset demo</button>`. Label change only; id and class are tested and must not change.
- **`.checkpoint.cp-done`** (`index.html` ~line 276–279): current style is `color: #6ee7b7; background: rgba(16,185,129,0.12); border: 1px solid rgba(16,185,129,0.25)`. SVG stroke inherits from `color` via `currentColor`, so setting `color: #fff; background: #10b981` will automatically make the checkmark white on a solid green circle — no inline SVG changes needed.
- **`checkpointCell()`** (`index.html` ~line 848): pure CSS-driven; the JS emits `<span class="checkpoint cp-done">…</span>`. No JS change needed — only the CSS block changes.
- **`test_index_html.py`**: existing tests check `id="btn-reset-demo"` (stable), not button label text. No test currently checks `.cp-done` CSS or `report_text` download. Tests that reference "Demo reset — platform is clean" and "demo_mode_disabled" check success banner text and JS branch labels — unaffected by the label change.

### Institutional Learnings

- None in `docs/solutions/` specific to this area.

## Key Technical Decisions

- **Data URI for report download**: consistent with the "no backend changes" scope boundary. `encodeURIComponent` is safe for all report text content. Browsers limit data URIs to ~2 MB, which is far above any AI report size.
- **CSS-only done checkmark**: the SVG stroke inherits `currentColor` from the parent `.checkpoint` element, so a single `color: #fff` change on `.cp-done` makes the icon white automatically. No SVG or JS changes needed.
- **Label change only (R4)**: `id="btn-reset-demo"` stays because tests and CSS selectors depend on it. Only the visible text changes.

## Implementation Units

- [ ] **Unit 1: Download report text button (R1–R3)**

**Goal:** Add a "Download report" anchor to the AI Report section that downloads `report_text` as `ai-report.txt`.

**Requirements:** R1, R2, R3

**Dependencies:** None

**Files:**
- Modify: `services/pacs_simulator/app/static/index.html`
- Test: `services/pacs_simulator/tests/test_index_html.py`

**Approach:**
- In `renderReportSection(s)`, after the early return for missing `report_text`, build a `downloadReport` anchor with `href="data:text/plain;charset=utf-8,${encodeURIComponent(s.report_text)}"` and `download="ai-report.txt"`.
- The `detail-section-actions` div should render whenever `report_text` is present (i.e., always at this point in the function), containing `downloadReport` followed by `downloadSr` (which may be an empty string).
- Use the same `btn btn-secondary` class and download SVG icon style as the existing SR download anchor.

**Patterns to follow:**
- `downloadSr` anchor in `renderReportSection` — same class, same SVG icon type, same `download` attribute pattern
- `detail-section-actions` div wrapping in `renderDetail` for the anonymisation section

**Test scenarios:**
- Happy path: HTML contains `download="ai-report.txt"` (filename attribute)
- Happy path: HTML contains `data:text/plain;charset=utf-8,` (data URI scheme in the template)
- Happy path: HTML contains the label text `Download report`
- Happy path: HTML contains `encodeURIComponent(s.report_text)` (the dynamic value expression)
- Edge case: the Download report button is inside the function body that only runs when `report_text` is truthy (verify the guard `if (!s.report_text) return` still precedes the new code)

**Verification:**
- `renderReportSection` always shows a "Download report" anchor when `report_text` is set.
- The anchor has `download="ai-report.txt"` and a `data:text/plain` href template.
- The SR download anchor (`downloadSr`) is still present and unchanged.
- All existing `test_sr_download_*` tests still pass.

---

- [ ] **Unit 2: Rename "Reset demo" button label (R4)**

**Goal:** Change the toolbar button text from "Reset demo" to "Reset".

**Requirements:** R4

**Dependencies:** None

**Files:**
- Modify: `services/pacs_simulator/app/static/index.html`
- Test: `services/pacs_simulator/tests/test_index_html.py`

**Approach:**
- In `index.html` ~line 516, change the text node `Reset demo` to `Reset`.
- No other change: `id`, `class`, `title`, and SVG are unchanged.

**Patterns to follow:**
- Existing `btn-reset-demo` button markup

**Test scenarios:**
- Happy path: HTML does NOT contain the string `Reset demo` (regression guard — the old label is gone)
- Happy path: the toolbar button with `id="btn-reset-demo"` is still present (id not broken)

**Verification:**
- `test_toolbar_buttons_present` still passes.
- No occurrence of "Reset demo" in the HTML source.

---

- [ ] **Unit 3: Filled green done checkpoint (R6–R7)**

**Goal:** Replace the translucent green tint on `.cp-done` with a solid filled emerald circle and white checkmark.

**Requirements:** R6, R7

**Dependencies:** None

**Files:**
- Modify: `services/pacs_simulator/app/static/index.html`
- Test: `services/pacs_simulator/tests/test_index_html.py`

**Approach:**
- Change `.checkpoint.cp-done` CSS:
  - `color`: change from `#6ee7b7` (light green text) to `#fff` (white, for checkmark SVG on green background)
  - `background`: change from `rgba(16,185,129,0.12)` (translucent) to `#10b981` (solid emerald)
  - `border`: change from `rgba(16,185,129,0.25)` (translucent) to `#059669` (solid slightly-darker emerald for depth) or remove the border entirely
- No change to `.checkpoint` base CSS, `.col-checkpoint` width (stays 56px), or the `checkpointCell()` JS function.
- No change to `.cp-pending`, `.cp-failed`, or `.cp-none`.

**Patterns to follow:**
- `.checkpoint.cp-pending` and `.checkpoint.cp-failed` as reference for the existing cell sizing; this unit only changes color values, not dimensions or structure.

**Test scenarios:**
- Happy path: HTML contains `background: #10b981` (solid fill) in the `.cp-done` block
- Happy path: HTML contains `color: #fff` in the `.cp-done` block (white icon)
- Regression: `.checkpoint.cp-pending` CSS is unchanged
- Regression: `col-checkpoint` width is still 56px

**Verification:**
- `.cp-done` CSS no longer contains `rgba` — the background is a solid hex color.
- Visual inspection: a done checkpoint cell shows a solid green filled circle with a visible white checkmark.
- Column widths and other checkpoint states are unaffected.

---

- [ ] **Unit 4: Rebuild pacs-simulator Docker image (R5)**

**Goal:** Ensure the running pacs-simulator container serves the latest `index.html` (including the "Show all tags" toggle from the prior commit).

**Requirements:** R5

**Dependencies:** Units 1–3 committed (so the rebuild picks up all changes in one pass)

**Files:**
- No code changes — this is a Docker deploy action.

**Approach:**
- After Units 1–3 are committed, run `docker compose up --build pacs-simulator -d` to rebuild the image from the current source and replace the running container in-place.

**Test scenarios:**
- Smoke: after rebuild, `GET http://localhost:3002/` returns HTML that contains `Show all tags` (confirming the new code is live)
- Smoke: after rebuild, `GET http://localhost:3002/` returns HTML that contains `Reset` but not `Reset demo`

**Verification:**
- Container is rebuilt and running.
- PACS Simulator UI in the browser shows the "Show all tags" toggle on any anonymised study, "Reset" in the toolbar, the green filled checkmarks, and the "Download report" button on any AI-reported study.

## System-Wide Impact

- **Interaction graph:** All four changes are contained within `index.html`. No backend routes, SSE handlers, or other services are affected.
- **Error propagation:** The data URI for `downloadReport` is built inline; a very long `report_text` will produce a long URL but will not throw. No error path needed.
- **State lifecycle risks:** None — label and CSS changes are stateless. The data URI is regenerated each render cycle.
- **API surface parity:** None — no backend surface changes.
- **Unchanged invariants:** All existing backend routes, SSE events, and test assertions on button IDs and endpoint URLs are unaffected.

## Risks & Dependencies

| Risk | Mitigation |
|------|------------|
| `encodeURIComponent` on a very long report text creates a very long data URI | AI reports in this demo are short; browser 2 MB data URI limit is not a practical concern |
| Rebuilding Docker image picks up uncommitted changes | Commit Units 1–3 before running Unit 4 rebuild |
| White checkmark SVG not visible if currentColor isn't inherited | `stroke` inherits `currentColor` from `.checkpoint` parent; no inline SVG stroke needed |

## Sources & References

- **Origin document:** [docs/brainstorms/2026-04-15-010-pacs-sim-ui-polish-requirements.md](docs/brainstorms/2026-04-15-010-pacs-sim-ui-polish-requirements.md)
- Related code: `services/pacs_simulator/app/static/index.html` — `renderReportSection`, `checkpointCell`, `.cp-done`, `btn-reset-demo`
- Related test: `services/pacs_simulator/tests/test_index_html.py`
