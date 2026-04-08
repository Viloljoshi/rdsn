---
date: 2026-04-02
topic: pacs-simulator-webhook-transport
---

# PACS Simulator — Replace Redis Pub/Sub with HTTP Webhooks

## Problem Frame

The current study-status push mechanism uses Redis Pub/Sub: backend services publish to a Redis channel, and the pacs-simulator subscribes via a background thread. The user wants plain HTTP webhooks instead — backend services POST directly to the pacs-simulator when a study status changes. The browser-side SSE transport is unchanged.

## Requirements

**Webhook Transport**

- R1. Backend services notify the pacs-simulator of study status changes via HTTP POST to a webhook endpoint on the pacs-simulator, replacing the current Redis Pub/Sub channel.
- R2. The shared `publish_study_status()` helper is updated to make an HTTP POST instead of `redis.publish()`. All 4 calling services (gateway, anon_engine, dicom_scp, restore_engine) continue to use the same helper — no per-service changes to call sites.
- R3. The webhook target URL is configured once in the shared package (environment variable), not per-service.
- R4. The webhook payload remains the same: `study_instance_uid`, `alias_id`, `org_id`, `status`.

**Pacs-Simulator Receiver**

- R5. The pacs-simulator exposes an HTTP endpoint that receives webhook POSTs and broadcasts the payload to connected SSE clients.
- R6. The pacs-simulator's Redis subscriber thread and Redis dependency (for pub/sub) are removed.

**Unchanged**

- R7. The browser SSE transport (`EventSource('/api/events')`) remains as-is.
- R8. All existing requirements from the study-level queue feature (R1–R5 in the original doc) remain unchanged.
- R9. Best-effort delivery — a failed webhook POST is logged but does not block or fail the calling service.

## Success Criteria

- Study status changes appear in the browser via SSE within 1 second, driven by HTTP webhook rather than Redis Pub/Sub.
- No Redis pub/sub usage remains in any service for study status events.
- The pacs-simulator no longer requires a Redis connection for event delivery (Redis dependency removed from its config and Dockerfile networking).

## Scope Boundaries

- No changes to the browser-side SSE mechanism.
- No authentication on the webhook endpoint (internal demo component).
- No retry/queue for failed webhook deliveries (best-effort, same as Redis pub/sub was).
- Study-level queue (R1–R5 from original doc) is already implemented and not being changed.

## Key Decisions

- **Shared helper, not per-service config**: `publish_study_status()` stays as the single call site abstraction. It switches from Redis publish to HTTP POST internally. The webhook URL is a single env var in the shared package.
- **Remove Redis from pacs-simulator**: The pacs-simulator currently joins the backend Docker network solely for Redis pub/sub. With webhooks, it can receive POSTs over the frontend network from the gateway (and backend network from other services), or stay on both networks. Planning should determine the simplest network topology.

## Dependencies / Assumptions

- The pacs-simulator is reachable by all 4 publishing services over Docker networking.
- The shared helper currently accepts a `redis_client` parameter — the signature will change to accept a webhook URL or use module-level config.

## Outstanding Questions

### Deferred to Planning

- [Affects R2, R3][Technical] Should the shared helper use a module-level configured URL, or should callers pass it? Current pattern passes `redis_client` — equivalent would be passing a URL or session.
- [Affects R6][Technical] Can the pacs-simulator be removed from the `backend` Docker network entirely, or do other services need to reach it?

## Next Steps

-> `/ce:plan` for structured implementation planning
