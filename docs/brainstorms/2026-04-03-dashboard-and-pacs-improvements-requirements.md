---
date: 2026-04-03
topic: dashboard-and-pacs-improvements
---

# Dashboard & PACS Simulator Improvements

## Problem Frame

After the initial pipeline integration, four usability issues remain:

1. **No auto-send option** — after anonymisation, studies sit idle until a user manually triggers delivery. In a real clinical workflow, the operator wants anonymised studies to automatically push to a destination PACS.
2. **No processing animation** — the study detail page shows status text but gives no visual indication that processing is actively happening (e.g. during anonymising/restoring).
3. **Download bug** — the dashboard download button saves the file as `.dcm` but the backend returns a ZIP archive, so only one file appears to download.
4. **PACS simulator event inaccuracy** — the SSE handler updates the status badge but never re-renders action buttons (Download / Send Back) when a study reaches `anonymised` or `delivered`. A full page reload is needed to see the correct actions. Additionally, the study row may not appear at all until a polling refresh if the first event arrives before the row exists.

## Requirements

**Auto-Send Configuration**

- R1. A three-way selector in the dashboard Settings page for auto-send mode after anonymisation: **Off** (disabled), **Same PACS** (send back to the source PACS that sent the study), or **Custom PACS** (send to a user-configured destination).
- R2. When "Custom PACS" is selected, the Settings page shows destination fields: AE title, host, and port.
- R3. When "Same PACS" is selected, no additional config is needed — the system uses the source PACS connection info recorded when the study was received.
- R4. The auto-send mode and destination config persist in the `platform_settings` table (same pattern as webhook URL).
- R5. When auto-send is enabled (either mode) and a study reaches `anonymised` status, the system automatically enqueues a deliver job with the appropriate destination.
- R6. When auto-send is "Off", behaviour is unchanged — manual delivery only.

**Study Detail Processing Animation**

- R7. Status badges for in-progress states (`anonymising`, `restoring`) display a pulsing/glowing animation to indicate active processing.
- R8. The animation applies in both the study detail page and the studies list.

**Download Bug Fix**

- R9. The dashboard download handler saves the file with a `.zip` extension (matching the backend's `application/zip` response), not `.dcm`.
- R10. The PACS simulator download links also produce correctly-named ZIP files.

**PACS Simulator Event Accuracy**

- R11. When a study status changes via SSE, the PACS simulator re-renders the entire row (badge + actions + timestamp), not just the badge.
- R12. When a study_status SSE event arrives for a study not yet in the DOM, the full study list reloads (already partially implemented — verify it works).
- R13. The `received` status should appear promptly after files are sent (currently requires a polling refresh to show the initial row).

## Success Criteria

- Auto-send toggle ON: uploading a DICOM folder through the PACS simulator results in the study automatically reaching `delivered` status without manual intervention.
- Processing states show visible animation in the dashboard.
- Download button produces a properly-named `.zip` file containing all anonymised DICOMs.
- PACS simulator studies panel updates status badges AND action buttons in real-time without page refresh throughout the full lifecycle: received → anonymising → anonymised → (auto-delivered or manual) → delivered.

## Scope Boundaries

- No multi-destination auto-send — one mode active at a time (Off / Same PACS / Custom PACS).
- No delivery retry/failure UI — if auto-delivery fails, it fails silently (same as manual delivery today).
- No changes to the pipeline itself (anon engine, restore engine) beyond wiring auto-send.
- No new database tables — reuse `platform_settings`.

## Key Decisions

- **Three-way auto-send**: Off / Same PACS / Custom PACS. "Same PACS" sends back to the source that sent the study; "Custom PACS" sends to a user-configured destination (AE title + host + port). Covers both the "return to sender" clinical workflow and the "forward to research PACS" workflow.
- **DB persistence**: auto-send config stored in `platform_settings` (same pattern as webhook URL) so it survives restarts.
- **Pulsing badge**: minimal CSS animation on in-progress status badges. No pipeline stepper redesign.

## Outstanding Questions

### Deferred to Planning

- [Affects R5][Technical] Where should auto-delivery be triggered — in the anon engine after marking `anonymised`, or in the gateway via a post-status-change hook? The anon engine is simpler (it already has Redis access to push deliver jobs) but means the anon engine needs to read config from the gateway or from its own env/DB.
- [Affects R3][Technical] For "Same PACS" mode, the source PACS connection info (AE title, host, port) needs to be recorded when the study is first received by the DICOM SCP. Check whether `handler.py` already stores this info or if a schema change is needed.
- [Affects R11][Technical] Should the PACS simulator SSE handler do a surgical DOM update per row, or just call `loadStudies()` on every event? The latter is simpler and avoids partial-render bugs.

## Next Steps

→ `/ce:plan` for structured implementation planning
