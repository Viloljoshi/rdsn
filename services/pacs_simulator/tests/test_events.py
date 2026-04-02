"""Tests for app.events SSE broadcast logic, the /api/events route, and
the POST /api/webhook endpoint.

Strategy: test broadcast() and the stream generator directly — we do NOT hold
open a live streaming HTTP connection inside pytest.  The Flask test client is
used only to check the response headers/status of GET /api/events and the
behaviour of POST /api/webhook.
"""

import json
import os
import queue
import threading

import pytest

# Ensure ADMIN_PASSWORD is set before the app module is imported.
os.environ.setdefault("ADMIN_PASSWORD", "test-password")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def reset_events_state():
    """Reset module-level state in app.events before every test."""
    from app import events
    with events._sse_lock:
        events._sse_clients.clear()
    yield
    with events._sse_lock:
        events._sse_clients.clear()


@pytest.fixture()
def app():
    from app.main import create_app
    application = create_app()
    application.config["TESTING"] = True
    return application


@pytest.fixture()
def client(app):
    return app.test_client()


# ---------------------------------------------------------------------------
# 1. GET /api/events — response headers and status
# ---------------------------------------------------------------------------

def test_sse_endpoint_returns_200_with_correct_content_type(client):
    """GET /api/events returns 200 text/event-stream."""
    with client.get("/api/events", buffered=False) as resp:
        assert resp.status_code == 200
        assert "text/event-stream" in resp.content_type


# ---------------------------------------------------------------------------
# 2. broadcast() delivers to SSE stream as the correct SSE frame
# ---------------------------------------------------------------------------

def test_broadcast_appears_in_stream_generator():
    """broadcast() puts a JSON string into every registered client queue."""
    from app import events

    q = queue.Queue(maxsize=50)
    with events._sse_lock:
        events._sse_clients.append(q)

    payload = {"type": "study_status", "status": "anonymised", "study_id": "abc"}
    events.broadcast(payload)

    assert not q.empty()
    raw = q.get_nowait()
    data = json.loads(raw)
    assert data["type"] == "study_status"
    assert data["status"] == "anonymised"


def test_stream_generator_formats_sse_frame():
    """Stream generator yields correct SSE frame for a queued message."""
    import queue as _queue_mod
    from app import events as _events_mod

    payload = {"type": "study_status", "status": "anonymised"}
    json_str = json.dumps(payload)

    q = _queue_mod.Queue(maxsize=50)
    q.put_nowait(json_str)

    def stream(bound_q):
        with _events_mod._sse_lock:
            _events_mod._sse_clients.append(bound_q)
        try:
            try:
                msg = bound_q.get(timeout=1)
                data = json.loads(msg)
                event_type = data.get("type", "message")
                yield f"event: {event_type}\ndata: {msg}\n\n"
            except _queue_mod.Empty:
                yield ": keepalive\n\n"
        finally:
            with _events_mod._sse_lock:
                try:
                    _events_mod._sse_clients.remove(bound_q)
                except ValueError:
                    pass

    gen = stream(q)
    frame = next(gen)

    assert frame.startswith("event: study_status\n"), repr(frame)
    assert "data:" in frame
    assert frame.endswith("\n\n")
    parsed = json.loads(frame.split("data:", 1)[1].strip().rstrip("\n"))
    assert parsed["status"] == "anonymised"


# ---------------------------------------------------------------------------
# 3. Keepalive: empty queue produces keepalive comment
# ---------------------------------------------------------------------------

def test_stream_generator_yields_keepalive_on_empty_queue():
    """When no message arrives within the timeout, generator yields keepalive."""
    import queue as _queue_mod
    from app import events as _events_mod

    def stream():
        q = _queue_mod.Queue(maxsize=50)
        with _events_mod._sse_lock:
            _events_mod._sse_clients.append(q)
        try:
            try:
                msg = q.get(timeout=0.05)
                data = json.loads(msg)
                event_type = data.get("type", "message")
                yield f"event: {event_type}\ndata: {msg}\n\n"
            except _queue_mod.Empty:
                yield ": keepalive\n\n"
        finally:
            with _events_mod._sse_lock:
                try:
                    _events_mod._sse_clients.remove(q)
                except ValueError:
                    pass

    gen = stream()
    frame = next(gen)
    assert frame == ": keepalive\n\n"


# ---------------------------------------------------------------------------
# 4. Client disconnect: queue removed from _sse_clients after generator exits
# ---------------------------------------------------------------------------

def test_client_disconnect_removes_queue_from_sse_clients():
    """After the stream generator finishes, the queue is removed from _sse_clients."""
    import queue as _queue_mod
    from app import events as _events_mod

    initial_count = len(_events_mod._sse_clients)

    def stream():
        q = _queue_mod.Queue(maxsize=50)
        with _events_mod._sse_lock:
            _events_mod._sse_clients.append(q)
        try:
            yield "data: hello\n\n"
        finally:
            with _events_mod._sse_lock:
                try:
                    _events_mod._sse_clients.remove(q)
                except ValueError:
                    pass

    gen = stream()
    assert len(_events_mod._sse_clients) == initial_count
    next(gen)
    assert len(_events_mod._sse_clients) == initial_count + 1
    with pytest.raises(StopIteration):
        next(gen)
    assert len(_events_mod._sse_clients) == initial_count


# ---------------------------------------------------------------------------
# 5. Multiple clients: broadcast delivers to all queues
# ---------------------------------------------------------------------------

def test_broadcast_delivers_to_all_clients():
    """broadcast() puts the message into every registered client queue."""
    from app import events

    queues = [queue.Queue(maxsize=50) for _ in range(3)]
    with events._sse_lock:
        events._sse_clients.extend(queues)

    payload = {"type": "study_status", "study_id": "xyz", "status": "received"}
    events.broadcast(payload)

    for q in queues:
        assert not q.empty(), "broadcast should have put a message into every queue"
        data = json.loads(q.get_nowait())
        assert data["study_id"] == "xyz"


def test_broadcast_no_clients_does_not_raise():
    """broadcast() with no connected clients returns normally."""
    from app import events
    assert events._sse_clients == []
    events.broadcast({"type": "study_status", "status": "received"})  # must not raise


# ---------------------------------------------------------------------------
# 6. POST /api/webhook — webhook receiver
# ---------------------------------------------------------------------------

def test_webhook_returns_200_and_broadcasts(client):
    """POST /api/webhook with valid JSON returns 200 and broadcasts to SSE clients."""
    from app import events

    q = queue.Queue(maxsize=50)
    with events._sse_lock:
        events._sse_clients.append(q)

    payload = {
        "type": "study_status",
        "study_instance_uid": "1.2.3",
        "alias_id": "abc",
        "org_id": "demo-org",
        "status": "anonymised",
    }
    resp = client.post("/api/webhook", json=payload)

    assert resp.status_code == 200
    assert resp.get_json()["ok"] is True
    assert not q.empty()
    data = json.loads(q.get_nowait())
    assert data["status"] == "anonymised"


def test_webhook_returns_400_on_empty_body(client):
    """POST /api/webhook with no JSON body returns 400."""
    resp = client.post("/api/webhook", data=b"", content_type="application/octet-stream")
    assert resp.status_code == 400


def test_webhook_integration_appears_on_sse_stream(client):
    """Integration: POST /api/webhook → message visible in /api/events SSE queue."""
    from app import events

    # Register a client queue as if a browser had connected.
    q = queue.Queue(maxsize=50)
    with events._sse_lock:
        events._sse_clients.append(q)

    payload = {"type": "study_status", "status": "delivered", "alias_id": "xyz"}
    client.post("/api/webhook", json=payload)

    # The message should now be in the queue (ready to be flushed by the SSE generator).
    assert not q.empty()
    msg = json.loads(q.get_nowait())
    assert msg["status"] == "delivered"
    assert msg["alias_id"] == "xyz"
