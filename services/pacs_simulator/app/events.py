"""SSE broadcast helpers.

Module-level state:
  _sse_clients — list of Queue objects, one per connected SSE client
  _sse_lock    — protects _sse_clients list mutations

Incoming study status events arrive via the POST /api/webhook endpoint
(see app/main.py) which calls broadcast() directly.
"""

import json
import logging
import queue
import threading

logger = logging.getLogger(__name__)

_sse_clients: list[queue.Queue] = []
_sse_lock = threading.Lock()


def broadcast(payload: dict) -> None:
    """Send *payload* as a JSON string to every registered SSE client queue."""
    json_str = json.dumps(payload)
    with _sse_lock:
        clients = list(_sse_clients)
    for q in clients:
        try:
            q.put_nowait(json_str)
        except queue.Full:
            # Slow / dead client — skip silently
            pass
