"""Redis pub/sub subscriber and SSE broadcast helpers.

Module-level state:
  _sse_clients — list of Queue objects, one per connected SSE client
  _sse_lock    — protects _sse_clients list mutations
  _started     — guards start_subscriber() so it is idempotent
"""

import json
import logging
import queue
import threading
import time

from shared.queue_names import STUDY_STATUS_CHANGED

logger = logging.getLogger(__name__)

_sse_clients: list[queue.Queue] = []
_sse_lock = threading.Lock()
_started = False
_started_lock = threading.Lock()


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


def _run_subscriber(redis_url: str) -> None:
    """Long-running loop: subscribe to STUDY_STATUS_CHANGED and broadcast messages.

    On any exception the loop sleeps 5 s and reconnects automatically.
    """
    import redis  # imported lazily so unit tests that mock redis don't need it at module load

    while True:
        try:
            client = redis.Redis.from_url(redis_url, decode_responses=True)
            pubsub = client.pubsub()
            pubsub.subscribe(STUDY_STATUS_CHANGED)
            logger.info("redis-subscriber: subscribed to %s", STUDY_STATUS_CHANGED)
            for msg in pubsub.listen():
                if msg["type"] == "message":
                    try:
                        data = json.loads(msg["data"])
                    except (json.JSONDecodeError, TypeError):
                        logger.warning("redis-subscriber: could not decode message: %r", msg["data"])
                        continue
                    broadcast(data)
        except Exception:
            logger.exception("redis-subscriber: connection error; retrying in 5 s")
            time.sleep(5)


def start_subscriber(redis_url: str) -> None:
    """Start the Redis subscriber daemon thread (idempotent — safe to call multiple times)."""
    global _started
    with _started_lock:
        if _started:
            return
        _started = True
    t = threading.Thread(
        target=_run_subscriber,
        args=(redis_url,),
        name="redis-subscriber",
        daemon=True,
    )
    t.start()
    logger.info("redis-subscriber: daemon thread started")
