---
date: 2026-04-15
topic: dashboard-study-download-button-fix
---

# Dashboard Study Download Button — Disabled and Broken for Post-Anonymisation Statuses

## Problem Frame

On the study detail page (`/studies/:aliasId`), the "Download Anonymised DICOM" button was non-functional for studies that had progressed past `anonymised` or `delivered` status. Studies routed through the AI vendor pipeline end up in `ai_result_received`, `ai_result_available`, `ai_result_delivered`, or `ai_result_failed` — all of which are post-anonymisation states where the anonymised file still exists in MinIO. The button was disabled for all of these. Two additional browser-compatibility bugs meant the download would silently fail even when the button was enabled.

## Requirements

**Status gate**
- R1. The Download Anonymised DICOM button must be enabled for all statuses that follow anonymisation completion: `anonymised`, `delivered`, `restoring`, `restored`, `ai_result_received`, `ai_result_available`, `ai_result_delivered`, `ai_result_failed`.
- R2. The button must remain disabled for pre-anonymisation statuses: `receiving`, `received`, `anonymising`, `blocked`.

**Browser compatibility**
- R3. The programmatic download anchor must be appended to `document.body` before `.click()` is called, and removed immediately after, to support Firefox (which ignores clicks on detached elements).
- R4. `URL.revokeObjectURL` must be called inside a `setTimeout` (≥ 100 ms) after `.click()`, not synchronously, to give the browser time to capture the object URL before it is released.

**User feedback**
- R5. While the download fetch is in progress, the button must show a spinner and "Downloading…" label and be disabled to prevent double-clicks.
- R6. If the fetch returns a non-2xx status or throws a network error, an inline error banner must appear below the download row. Silent failure is not acceptable.

## Success Criteria

- Clicking the Download button on a study with `ai_result_delivered` status triggers a ZIP download in Chrome and Firefox.
- A failed download (e.g. 404 from the API) shows a visible error message rather than doing nothing.
- Double-clicking the button during an in-flight download does not trigger a second request.

## Scope Boundaries

- No change to the gateway `/studies/{alias_id}/anonymised` endpoint — it already works correctly and does not enforce a status check on download.
- No change to `canRestore` — restore is intentionally gated to `anonymised` and `delivered` only.
- No change to the AI result statuses' own download flow (the "Download Results" button for AI SR files).

## Key Decisions

- **Allowed status set is explicit, not derived** — Using a `Set` literal makes it easy to audit which statuses grant download access without computing set differences from pipeline stages.
- **No server-side status enforcement on download** — The gateway endpoint intentionally omits a status check on download (only org ownership is validated). The client-side gate is a UX affordance, not a security control.

## Next Steps

→ Fix is implemented. No further planning needed.
