---
date: 2026-04-15
topic: pacs-sim-upload-fix-and-ai-vendor-ui
---

# PACS Simulator Upload Fix + AI Vendor Simulator UI

## Problem Frame

Two demo blockers exist in the simulator layer:

1. The PACS simulator's file-upload panel is broken — the "Browse Files" button does
   not respond to clicks, and dragging a DICOM file anywhere on the page causes the
   browser to navigate away (download the file) instead of uploading it. This prevents
   the demo from even starting (can't get a study into the queue).

2. The AI vendor simulator has no UI. During a demo it is a black box — the presenter
   has no way to show the audience that the AI vendor received the study and is
   generating a result, which undermines the narrative.

## Requirements

**PACS Simulator — upload bug fixes**

- R1. Clicking "Browse Files" opens the OS file picker and lets the user select `.dcm`
  files (or any file, since DICOM files sometimes have no extension). Selected files are
  sent to `/api/send` and appear in the queue panel.
- R2. Dragging files anywhere on the page does not cause browser navigation. The
  browser's default drag-and-drop handling (navigate to dropped file) is suppressed at
  the document level.
- R3. Dropping files onto the designated drop zone collects them and uploads them as
  before; dropping anywhere else outside the drop zone suppresses browser navigation
  but does not attempt to upload (the drop zone's visual affordance makes intent clear).
- R4. The drag-over visual state (gradient glow, border change) remains stable when the
  cursor moves over child elements (icon, text, buttons) within the drop zone — the
  `dragleave` false-fire on child entry is corrected.

**AI Vendor Simulator — status UI**

- R5. The `ai-vendor-simulator` service exposes a simple web UI accessible at its
  exposed port (e.g. `http://localhost:<port>`) showing a real-time status list of
  studies it has processed.
- R6. Each study entry shows: Study Instance UID (truncated for readability), number of
  DICOM files received in the association, current status (Received / Processing /
  SR Sent / Send Failed), and a timestamp.
- R7. Status updates in the UI without requiring a page refresh (polling every 2–3
  seconds or SSE is acceptable).
- R8. The UI style is visually consistent with the PACS simulator — same dark theme,
  same card/panel structure — so both simulators look like a coherent demo suite.
- R9. The web server is lightweight and does not interfere with the DICOM SCP process
  (runs alongside it in the same container, different thread/process, different port).
- R10. The UI port is configurable via env var (default: `8090` to avoid conflicts),
  documented in `.env.example`.

## Success Criteria

- Clicking "Browse Files" in the PACS simulator opens the file picker on Chrome, Firefox,
  and Safari.
- Dragging a `.dcm` file to the browser tab bar or page background does NOT download the
  file or navigate away.
- Dropping a file onto the drop zone still uploads it correctly.
- During a demo: after sending a study from the PACS simulator, the AI vendor UI at
  `http://localhost:8090` shows the study move from "Received" → "Processing" →
  "SR Sent" within ~5 seconds.

## Scope Boundaries

- No persistent storage — AI vendor study list is in-memory, cleared on restart.
- No DICOM viewer in the AI vendor UI — status list only, no file download.
- No auth on the AI vendor UI (demo-only service, same as pacs-simulator).
- No change to the AI vendor's DICOM SCP logic — only add HTTP layer alongside it.
- PACS simulator drop zone still only accepts `.dcm` files (filtering preserved); the
  fix is only at the pointer-events and document-drag level.
- No change to the pacs-simulator backend (`/api/send`, `/api/queue`, etc.).

## Key Decisions

- **Document-level drag prevention (not drop zone enlargement)**: Preventing default
  at the document level is the minimal fix — it suppresses browser navigation everywhere
  without redesigning the drop zone layout.
- **`pointer-events: none` on `::before`**: The CSS `::before` pseudo-element on
  `.drop-wrapper` is `position: absolute; inset: 0` with no `pointer-events: none`,
  making it intercept clicks. Adding `pointer-events: none` unblocks the buttons with
  zero visual change.
- **Dragleave stability via relatedTarget check**: `dragleave` fires when the cursor
  moves to a child element; guard with `event.relatedTarget` to avoid flicker.
- **Flask + background thread for AI vendor HTTP**: The pacs-simulator already uses
  this pattern (Flask + SCP thread). Mirror it exactly in ai-vendor-simulator.
- **SSE or 3s polling for AI vendor UI**: Polling is simpler given the low update
  frequency (one study every few seconds); SSE can be used if polling feels laggy.

## Dependencies / Assumptions

- The ai-vendor-simulator container's HTTP port must be published in `docker-compose.yml`
  so it is reachable from the host browser.
- The ai-vendor-simulator's `_conn_datasets` and status tracking live in `main.py`;
  the new HTTP layer reads from the same in-memory store (shared via module-level state,
  same process).

## Outstanding Questions

### Deferred to Planning

- [Affects R9][Technical] Determine whether Flask runs in the same process as the SCP
  main thread (using a background thread for Flask) or as a separate subprocess — confirm
  which pattern the pacs-simulator uses and mirror it exactly.
- [Affects R7][Technical] Decide between SSE and polling for the AI vendor UI status
  updates — verify whether Flask's `stream_with_context` SSE pattern works cleanly
  alongside the SCP thread without blocking.
- [Affects R1][Needs research] Confirm whether relaxing `accept=".dcm"` to
  `accept=".dcm,application/dicom"` improves cross-platform compatibility without
  breaking the existing `.dcm` filter in the JS upload handler.

## Next Steps

→ `/ce:plan` for structured implementation planning
