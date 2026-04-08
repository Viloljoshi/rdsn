---
title: "Replace Redis Pub/Sub with HTTP Webhooks for Inter-Service Study Status Events"
date: 2026-04-02
category: integration-issues
module: event-delivery-system
problem_type: integration_issue
component: development_workflow
symptoms:
  - pacs-simulator required a Valkey/Redis container just to receive study status events
  - Background subscriber thread (_run_subscriber) added startup lifecycle complexity
  - Inter-service event flow was invisible in code — only discoverable via Redis channel names
  - Debugging event delivery required inspecting Redis channel state, not HTTP logs
root_cause: incomplete_setup
resolution_type: code_fix
severity: medium
tags:
  - webhooks
  - event-driven-architecture
  - inter-service-communication
  - redis-replacement
  - http-post
  - event-publisher
  - pacs-simulator
  - shared-package
---

# Replace Redis Pub/Sub with HTTP Webhooks for Inter-Service Study Status Events

## Problem

The `publish_study_status()` shared helper used Redis Pub/Sub to deliver study pipeline events to the PACS Simulator demo client. This required the pacs-simulator to maintain a background subscriber thread and a Valkey dependency — unnecessary overhead for a fire-and-forget, best-effort notification that only needs to reach one consumer.

## Symptoms

- pacs-simulator needed `REDIS_URL` and `valkey: condition: service_healthy` in docker-compose even though it never queued jobs
- `events.py` contained `_run_subscriber` / `start_subscriber` / `_started_lock` thread lifecycle code
- Adding new status-publishing call sites required passing `redis_client` as a positional arg, coupling all callers to the Redis dependency
- Event delivery path was implicit: code said `redis_client.publish(STUDY_STATUS_CHANGED, ...)` with no visible link to the pacs-simulator receiver

## What Didn't Work

This was a planned refactor, not a bug hunt. The complexity of the previous design was the motivator:

- **Redis Pub/Sub** provided at-least-once delivery semantics that were unnecessary — if the pacs-simulator missed an event (restarting), it was acceptable. The persistence guarantee bought nothing but added infrastructure.
- **Background subscriber thread** required careful startup sequencing, a `_started` idempotency guard, and a thread-safe lock — three coordination points for a task that HTTP handles statelessly.

## Solution

### 1. Rewrite `publish_study_status()` to use HTTP POST (stdlib only)

**Before** (`packages/shared/shared/event_publisher.py`):
```python
def publish_study_status(redis_client, *, study_instance_uid, alias_id, org_id, status):
    try:
        redis_client.publish(STUDY_STATUS_CHANGED, json.dumps({
            "study_instance_uid": study_instance_uid,
            "alias_id": alias_id,
            "org_id": org_id,
            "status": status,
        }))
    except Exception:
        logger.error("publish_study_status failed ...", exc_info=True)
```

**After**:
```python
import urllib.request

def publish_study_status(
    *,
    study_instance_uid: Optional[str],
    alias_id: Optional[str],
    org_id: str,
    status: str,
) -> None:
    """POST a study status change event to PACS_WEBHOOK_URL.

    No-op when the env var is unset or empty — services run normally
    without a pacs-simulator (e.g. production).
    """
    url = os.environ.get("PACS_WEBHOOK_URL", "")
    if not url:
        return
    try:
        payload = json.dumps({
            "study_instance_uid": study_instance_uid,
            "alias_id": alias_id,
            "org_id": org_id,
            "status": status,
        }).encode()
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=3)
    except Exception:
        logger.error(
            "publish_study_status failed for org_id=%s status=%s",
            org_id, status,
            exc_info=True,
        )
```

### 2. Remove Redis subscriber from pacs-simulator; add webhook endpoint

**`services/pacs_simulator/app/events.py`** — deleted: `_run_subscriber`, `start_subscriber`, `_started`, `_started_lock`, `time`, `redis` lazy import, `STUDY_STATUS_CHANGED` import. Kept `broadcast()` and SSE client management unchanged.

**`services/pacs_simulator/app/main.py`** — removed `events.start_subscriber(config.REDIS_URL)` from `create_app()`. Added:
```python
@app.route("/api/webhook", methods=["POST"])
def receive_webhook() -> Response:
    payload = request.get_json(silent=True)
    if not payload:
        return jsonify({"error": "expected JSON body"}), 400
    _events_mod.broadcast(payload)
    return jsonify({"ok": True})
```

**`services/pacs_simulator/app/config.py`** — removed `REDIS_URL` var.

### 3. Wire `PACS_WEBHOOK_URL` in docker-compose

```yaml
# Added to: gateway, anon-engine, dicom-scp, restore-engine
environment:
  PACS_WEBHOOK_URL: ${PACS_WEBHOOK_URL:-http://pacs-simulator:3002/api/webhook}

# pacs-simulator: removed REDIS_URL and valkey depends_on
# pacs-simulator: kept on backend network (backend services POST to it)
networks:
  - frontend
  - backend   # required — backend services POST webhooks here
```

### 4. Update all 9 call sites (5 files)

Remove the `redis_client,` positional arg from every `publish_study_status(...)` call:

```python
# Before
publish_study_status(rdb, study_instance_uid=uid, alias_id=alias, org_id=org, status="anonymised")

# After
publish_study_status(study_instance_uid=uid, alias_id=alias, org_id=org, status="anonymised")
```

Files changed: `gateway/app/routers/studies.py` (2), `anon_engine/anon_engine/main.py` (3), `dicom_scp/dicom_scp/handler.py` (2), `dicom_scp/dicom_scp/deliver.py` (1), `restore_engine/restore_engine/main.py` (1).

### 5. Update tests: replace `redis.publish` assertions

```python
# Before (in 4 test files)
from shared.queue_names import STUDY_STATUS_CHANGED
redis_mock.publish.assert_called_once_with(STUDY_STATUS_CHANGED, json.dumps({...}))

# After
# publish_study_status now uses HTTP POST (not Redis publish) — no redis.publish assertion
```

New test pattern for the shared helper itself (in `packages/shared/tests/test_event_publisher.py`):
```python
def test_happy_path(monkeypatch):
    monkeypatch.setenv("PACS_WEBHOOK_URL", "http://pacs-simulator:3002/api/webhook")
    with patch("shared.event_publisher.urllib.request.urlopen") as mock_open, \
         patch("shared.event_publisher.urllib.request.Request") as mock_req:
        mock_req.return_value = MagicMock()
        publish_study_status(org_id="org", alias_id="uuid",
                              study_instance_uid="1.2.3", status="anonymised")
    mock_open.assert_called_once()

def test_no_url_is_noop(monkeypatch):
    monkeypatch.delenv("PACS_WEBHOOK_URL", raising=False)
    with patch("shared.event_publisher.urllib.request.urlopen") as mock_open:
        publish_study_status(org_id="org", alias_id="uuid",
                              study_instance_uid="1.2.3", status="anonymised")
    mock_open.assert_not_called()
```

## Why This Works

1. **HTTP replaces the Pub/Sub channel cleanly**: The pacs-simulator was the only subscriber. One producer → one consumer maps perfectly to a direct HTTP POST. Pub/Sub's fan-out capability was never needed.

2. **Fire-and-forget semantics are preserved**: All exceptions from `urlopen` are caught and logged at ERROR level without re-raising. A down or unreachable pacs-simulator never blocks the study pipeline. This matches the prior Redis Pub/Sub guarantee.

3. **Environment-driven enablement**: `PACS_WEBHOOK_URL` unset → no-op. The same service image works in production (no pacs-simulator) and demo (webhook target set). No code branching needed.

4. **SSE delivery to the browser is unchanged**: `broadcast()` and `GET /api/events` in pacs-simulator are untouched. Only the event source changed from a Redis subscriber thread to an HTTP POST endpoint.

5. **Network topology becomes explicit**: Backend services declare their dependency on pacs-simulator via an env var with a concrete URL. The dependency is visible in `docker-compose.yml` and greppable in code.

## Prevention

- **Use HTTP webhooks (not Pub/Sub) for single-consumer UI-facing events**: Redis queues (ANON_JOBS, RESTORE_JOBS, DELIVER_JOBS) are right for job distribution with persistence. Pub/Sub is overhead when there is one known consumer — use a direct POST instead.
- **Always read webhook URLs from env vars with sensible defaults**: `os.environ.get("PACS_WEBHOOK_URL", "")` makes the target configurable and the no-op path automatic for environments without the receiver.
- **Keep pacs-simulator on the `backend` Docker network even after removing queue dependencies**: Backend services need to POST to `http://pacs-simulator:3002/api/webhook`. Removing the network membership silently breaks webhook delivery with no error at startup.
- **When adding `shared` as a dependency to a new service**, add both the `dependencies` entry and the `[tool.uv.sources]` block in `pyproject.toml`, then run `uv lock`. Missing the sources block causes `ModuleNotFoundError` at build time even if the dependency appears in the lock file.
- **Test both URL-set and URL-unset paths**: Any function gated on an env var must have tests for both cases using `monkeypatch.setenv` / `monkeypatch.delenv`.
- **When migrating call sites from `f(client, *, ...)` to `f(*, ...)`, search all callers with grep**: `grep -r "publish_study_status" services/` finds all 9 sites. Missing one causes a `TypeError` at runtime (unexpected positional argument) that only surfaces when that status transition is exercised.

## Related Issues

- Origin requirements: `docs/brainstorms/2026-04-02-003-webhook-transport-requirements.md`
- Implementation plan: `docs/plans/2026-04-02-003-refactor-webhook-transport-plan.md` (status: completed)
- Parent feature (study-level queue): `docs/plans/2026-04-02-002-feat-pacs-sim-study-queue-webhooks-plan.md`
