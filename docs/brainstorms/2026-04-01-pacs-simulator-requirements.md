---
date: 2026-04-01
topic: pacs-simulator
---

# PACS Simulator — Demo Client Application

## Problem Frame

The existing demo requires a presenter to type `storescu` CLI commands and manually paste JWT tokens into curl commands to show the full pipeline. This creates friction during live demos, especially for the executive audience segment who expects a polished experience. A dedicated Python web application that acts as both PACS sender and client — bundled with the platform and spun up separately — lets the presenter run the entire demo from a single browser tab with drag-and-drop file sending and one-click restore.

## Requirements

**File Sending (PACS Role)**
- R1. The app provides a drag-and-drop zone in the browser UI where the presenter can drop one or more `.dcm` files.
- R2. Each dropped file is added to a send queue and dispatched to the platform's DICOM SCP via C-STORE (port 11112, AE title `DICOM_SCP`) one at a time, sequentially.
- R3. A per-file status row is shown in the upload zone (queued → sending → done / failed), updating in real time as each file is processed.
- R4. Files in the queue that have not yet been sent show a `queued` state so the presenter can see the pending work.

**Studies Panel (Client Role)**
- R5. The app displays a live studies list, polling the platform's REST API every 3–5 seconds.
- R6. Each study row shows: alias ID, current pipeline status badge, and `updated_at` timestamp.
- R7. Status badge colours match the admin dashboard conventions (received/grey, anonymising/blue, anonymised/green, restoring/amber, restored/purple).
- R8. The studies list auto-refreshes without requiring a page reload.

**Download Actions**
- R9. An anonymised study shows a **Download Anonymised** button that fetches the file via the platform's REST API and saves it to the browser.
- R10. A restored study shows a **Download Restored** button that fetches the restored file from the platform.

**Restore Trigger (AI Vendor Simulation)**
- R11. An anonymised study shows a **Send Back →** button.
- R12. Clicking **Send Back →** downloads the anonymised DICOM from the platform and immediately re-uploads it as the processed file via `POST /studies/{alias_id}/restore`.
- R13. The button is disabled and shows a spinner while the operation is in progress.
- R14. On success, the study status in the panel updates to `restoring` within one polling cycle.

**Authentication**
- R15. The app authenticates automatically with the platform on startup using the `admin` demo credentials. No login form is shown to the presenter.
- R16. If the token expires during a session, the app re-authenticates silently without requiring user interaction.

**Deployment**
- R17. The app runs as a separate Docker container, bundled in `docker-compose.yml` but not started by default with `make up` — started explicitly with `docker compose up pacs-simulator`.
- R18. The app is accessible at `http://localhost:3002` in the browser.
- R19. The container connects to the platform's gateway and DICOM SCP via the `frontend` Docker network; all REST calls are proxied server-side (no direct browser-to-gateway calls).
- R20. The gateway URL and DICOM SCP host/port are configurable via environment variables (defaulting to `http://gateway:8000` and `dicom-scp:11112` inside Docker).

## Success Criteria

- Presenter can drag a `.dcm` file onto the app, see it appear in the studies list with `received` status, watch it transition to `anonymised`, click **Send Back →**, and see it reach `restored` — all without leaving the browser or typing any commands.
- The app can be started with a single `docker compose up pacs-simulator` from a clean environment with no additional setup.
- A non-technical presenter can run the full demo flow without referring to the runbook.

## Scope Boundaries

- No DICOM C-FIND / C-MOVE / C-GET — file sending is C-STORE only; file retrieval is via REST API.
- No DICOM viewer or image rendering — download only.
- No multi-org or multi-user support — single demo org, admin credentials hardcoded.
- No real AI processing of DICOM files — **Send Back →** re-uploads the anonymised file as-is.
- No file management (rename, delete) — the studies list reflects platform state only.
- No audit log viewer — that remains the admin dashboard's responsibility.

## Key Decisions

- **Web UI over desktop/CLI**: Browser-based allows drag-and-drop natively, works on any OS, and is shareable on a screen share without install friction.
- **One-click restore (not auto)**: Presenter controls the moment of the restore transition to narrate it for the audience; auto-restore would cause the status to change before they can comment on it.
- **Separate container, not default-started**: The platform's `make up` brings up the backend stack; the simulator is an optional demo tool, not a production service. Keeping it opt-in prevents port conflicts and confusion in non-demo environments.
- **Admin auto-login**: Adding a login screen to the simulator adds zero demo value and extra friction; the admin credential is already known to the presenter.

## Key Decisions (continued)

- **Sequential send queue**: Files are sent one at a time to avoid concurrent C-STORE associations overwhelming the SCP. Per-file status rows make queue progress visible to the presenter.
- **Proxy REST via simulator backend**: All gateway API calls are made server-side by the Python process. The browser only talks to `pacs-simulator:3002`. No CORS config changes needed on the gateway.

## Dependencies / Assumptions

- Platform is running and healthy (`make up` has completed successfully).
- `docker-compose.yml` already defines the `frontend` Docker network that the gateway and DICOM SCP are reachable on.

## Outstanding Questions

### Deferred to Planning
- [Affects R1–R2][Technical] Which Python web framework is best suited for drag-and-drop file upload + SSE/polling in a single lightweight service? (Streamlit, Gradio, FastAPI + HTMX, or Flask + JS)
- [Affects R16][Technical] Does the simulator need its own `pyproject.toml` workspace member, or should it be a standalone `requirements.txt` service?

## Next Steps
→ `/ce:plan` for structured implementation planning.
