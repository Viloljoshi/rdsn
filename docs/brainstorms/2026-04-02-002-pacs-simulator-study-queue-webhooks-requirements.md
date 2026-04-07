---
date: 2026-04-02
topic: pacs-simulator-study-queue-webhooks
---

# PACS Simulator — Study-Level Queue & Webhook-Driven Status

## Problem Frame

The PACS simulator send queue and study status panel were built when the platform processed individual DICOM files. Now that the platform operates at study level (grouping all SOPs for a StudyInstanceUID into one pipeline unit), the simulator is misaligned in two ways:

1. **Queue granularity**: The queue shows one row per file. A 200-image CT study produces 200 rows, which is noisy and uninformative.
2. **Status polling**: The browser polls `/api/queue` and `/api/studies` on a timer. This means status updates arrive up to several seconds late and every client hammers the gateway repeatedly even when nothing has changed.

Users demoing the platform need the queue and study panel to reflect the study-level reality and update instantly as pipeline stages complete.

## Requirements

**Send Queue — Study-Level Grouping**

- R1. Uploaded DICOM files are grouped by `StudyInstanceUID` extracted from the DICOM header. Each unique study appears as one queue entry, regardless of how many files it contains.
- R2. A queue entry displays: a recognisable study identifier (e.g., truncated StudyInstanceUID or PatientName if present), file count, and overall send status (`queued` / `sending` / `done` / `failed`).
- R3. Files added while their study is already queued or sending are appended to that study's entry (late-arriving files join the same send batch).
- R4. All files belonging to a study are sent in a single C-STORE session (one association per study, all files streamed through it). This mirrors what the deliver worker already does.
- R5. If a file cannot be parsed as DICOM or has no StudyInstanceUID, it falls back to a per-file entry (graceful degradation, no silent discard).

**Study Status — Webhook Push**

- R6. The platform publishes a notification whenever a study's status changes (all transitions: `receiving` → `received` → `anonymising` → `anonymised` → `delivered` → `restoring` → `restored`). Each notification carries at minimum: `study_instance_uid`, `alias_id`, `org_id`, and `status`.
- R7. The PACS simulator receives these notifications without polling — the push arrives at the simulator, which then forwards it to connected browsers.
- R8. The browser study panel updates in real time as each pipeline stage completes, with no manual refresh required.
- R9. The browser reconnects automatically if the real-time connection to the PACS simulator drops.

**Frontend Cleanup**

- R10. The `setInterval` polling loops for both `/api/queue` and `/api/studies` are removed and replaced with the push-driven mechanism.
- R11. The restore button is disabled (with a visible "restoring…" label) from the moment it is clicked until a `restoring` → `restored` push arrives for that study, preventing double-submission.

## Success Criteria

- A 100-file CT study upload appears as one queue entry, transitions through `queued → sending → done`, and the browser reflects each state change within 1 second of it happening on the server.
- After triggering restore, the study status badge updates from `restoring` to `restored` in the browser within 1 second of the restore engine completing — without any page refresh or polling.
- No `setInterval` calls remain in the frontend JavaScript for queue or study status.

## Scope Boundaries

- No changes to the gateway's REST API surface (no new REST endpoints added to the gateway for this feature).
- No authentication on the webhook/push channel — this is an internal demo component.
- No persistent webhook delivery guarantees (best-effort push; a missed event is corrected on next page load which fetches current state via the existing `/api/studies` REST call).
- The PACS simulator does not need to support multiple simultaneous users with isolated views — a single shared event stream is sufficient for demo scope.

## Key Decisions

- **All status transitions push**: Every state change is broadcast, not just the actionable ones. This gives the demo a live "pipeline progress" feel.
- **Push transport (planning decision)**: Whether to use Redis pub/sub (pacs_sim subscribes, decoupled from gateway) or a direct HTTP webhook call (gateway → pacs_sim URL) is deferred to planning — both are viable, and the right choice depends on what the planner finds easiest given current infra.
- **Browser transport**: SSE (Server-Sent Events) is preferred over WebSocket — it is unidirectional, simpler to implement in Flask, and sufficient since the browser only needs to receive, not send.

## Dependencies / Assumptions

- The platform already has Redis/Valkey available in all services — no new infra required for pub/sub if that transport is chosen.
- The PACS simulator runs as a single Gunicorn worker (single process, single thread pool) — SSE state can be held in-process without a broker.

## Outstanding Questions

### Deferred to Planning

- [Affects R6, R7][Technical] Which service(s) should publish status-change events, and at what layer — directly in the status-update DB calls, or via a shared helper? How many call sites need to be touched?
- [Affects R7][Technical] Redis pub/sub vs. direct HTTP callback from gateway to pacs_sim — which fits the current service topology better? (Redis pub/sub avoids gateway needing to know the pacs_sim URL; HTTP callback avoids adding a Redis dependency to the gateway.)
- [Affects R8, R9][Technical] Flask SSE implementation approach — background thread broadcasting to a queue per client, or a pub/sub fan-out mechanism?

## Next Steps

→ `/ce:plan` for structured implementation planning
