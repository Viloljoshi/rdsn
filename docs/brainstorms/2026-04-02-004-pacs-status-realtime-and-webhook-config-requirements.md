---
date: 2026-04-02
topic: pacs-status-realtime-and-webhook-config
---

# PACS Simulator Real-Time Status & Configurable Webhook URL

## Problem Frame

Two related gaps in the current platform:

1. **Bug — status never updates in real-time in PACS Simulator**: When backend services publish `anonymised`, `delivered`, `restoring`, or `restored` status events, the studies table in the PACS Simulator UI does not update. The root cause is a mismatch: `publish_study_status()` sends a webhook payload with no `type` field, so the SSE stream emits `event: message`, but the frontend JavaScript only listens for `event: study_status`. The listener never fires.

2. **Feature — webhook URL is not configurable at runtime**: The URL that backend services POST status events to (`PACS_WEBHOOK_URL`) is fixed at deploy time via environment variables. Operators cannot change it without restarting services. A settings page in the admin dashboard is needed so the target webhook URL can be viewed and changed at runtime, with the change persisting across restarts.

Both issues affect anyone operating or demoing the platform — the real-time pipeline view in the PACS Simulator is broken, and adapting the webhook target to different environments requires touching `docker-compose.yml`.

## Requirements

**Bug Fix: Real-Time Status in PACS Simulator**

- R1. When a study transitions to any status (`receiving`, `received`, `anonymising`, `anonymised`, `delivered`, `restoring`, `restored`), the status badge in the PACS Simulator studies table updates in real-time without a page reload.
- R2. The `publish_study_status()` shared helper includes a `type` field in the webhook JSON payload so the SSE stream emits the correct named event that the frontend JavaScript is already listening for (`study_status`).
- R3. The "Send Back →" and "↓ Anonymised" action buttons appear on the correct row as soon as the study reaches `anonymised` or `delivered` status — no full page refresh required.

**Feature: Configurable Webhook URL via Admin Dashboard**

- R4. The admin dashboard has a Settings page (new route, linked from the nav) where the current PACS Simulator webhook URL is displayed.
- R5. An operator can change the webhook URL from the Settings page and save it. The new URL takes effect immediately — the next `publish_study_status()` call uses it.
- R6. The webhook URL is persisted in the database so it survives service restarts. The env-var `PACS_WEBHOOK_URL` continues to serve as the initial default (used to seed the DB on first start if no value is stored yet).
- R7. The gateway exposes a config API (`GET` and `PUT/PATCH`) for the webhook URL that the admin dashboard reads from and writes to. All services that call `publish_study_status()` read the URL from this API at call time (or with a short in-process cache), rather than reading it solely from the env var.
- R8. If the stored webhook URL is cleared/empty, `publish_study_status()` falls back to the `PACS_WEBHOOK_URL` env var. If both are empty, the function is a no-op (existing behaviour).

## Success Criteria

- Uploading a `.dcm` file in the PACS Simulator shows the status badge progressing from `receiving` → `received` → `anonymising` → `anonymised` in real time with no page reload.
- Changing the webhook URL in the admin dashboard Settings page and saving it causes the very next status event from the backend to POST to the new URL.
- Restarting all services after changing the webhook URL in the UI retains the new URL (not reverted to the env-var default).

## Scope Boundaries

- No webhook delivery testing or "ping" button from the Settings UI (not needed for demo).
- No per-service webhook URL overrides — one global URL for all services.
- No webhook URL format validation beyond non-empty string check on save.
- The existing `PACS_WEBHOOK_URL` env var remains supported as the seeding default; removing it is out of scope.
- No auth-level changes — the Settings page is accessible to any logged-in admin dashboard user (same as the existing Studies and Audit pages).

## Key Decisions

- **`type: "study_status"` added to webhook payload**: The frontend already listens for this event name. Adding the field to the payload is the minimal fix — no changes to the SSE stream logic or the frontend JS.
- **DB-persisted, gateway-served config**: Storing the URL in the ledger DB and serving it via a gateway config endpoint means all services share a single source of truth without needing individual restarts. The alternative (env-var only) was ruled out because it can't satisfy R5/R6.
- **Env var as DB seed / fallback**: On first start the gateway seeds the DB with `PACS_WEBHOOK_URL` if no value is yet stored. This preserves the existing deployment story.

## Dependencies / Assumptions

- The ledger DB schema needs a small `platform_settings` table (key/value). Planning should verify whether a migration is needed or if it can reuse an existing mechanism.
- Services that call `publish_study_status()` (gateway, anon-engine, dicom-scp, restore-engine) must be able to reach the gateway config endpoint. All are already on the `backend` Docker network. Gateway calling itself for its own webhook URL calls can be handled in-process without an HTTP round-trip.

## Outstanding Questions

### Deferred to Planning

- [Affects R7][Technical] How should workers (anon-engine, dicom-scp, restore-engine) fetch the webhook URL from the gateway config endpoint — per-call HTTP fetch with a short TTL in-process cache, or a startup-time fetch with periodic refresh? Planners should evaluate latency and failure-mode trade-offs.
- [Affects R7][Technical] Should `publish_study_status()` in the shared package accept an optional `webhook_url` override param (so callers can inject the fetched URL), or should it make its own HTTP call to the config endpoint internally? Evaluate coupling vs. simplicity.
- [Affects R6][Technical] Schema for `platform_settings` table — single-row config vs. key-value pairs. Planners should decide based on whether other settings are likely to be added.

## Next Steps

→ `/ce:plan` for structured implementation planning
