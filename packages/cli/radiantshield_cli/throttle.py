"""Concurrency + rate limiting for bulk runs (plan §7).

Two independent knobs:

* **Concurrency** — a bounded ``ThreadPoolExecutor`` (threads, not asyncio, to
  match the codebase and because DICOM/HTTP I/O here is blocking).
* **Rate** — a token-bucket limiter capping *items started per minute*, so a
  bulk run can't hammer a production PACS during business hours.

``run_pool`` ties them together and invokes a progress callback as each item
finishes, so the CLI layer can drive a ``rich`` progress bar without knowing
about threads.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Callable, Iterable, Sequence, TypeVar

T = TypeVar("T")
R = TypeVar("R")

# Max initial burst (tokens) before the limiter smooths to a steady rate. Kept
# small (≈ the default worker count) so the pool can fill once, then items are
# spaced out — a full minute of burst would defeat the point of protecting a
# production PACS.
_MAX_BURST = 4.0


class RateLimiter:
    """Token-bucket limiter. ``rate_per_min <= 0`` disables limiting.

    ``acquire()`` blocks until a token is available. After an initial burst of
    up to ``_MAX_BURST`` items, throughput is smoothed to ``rate_per_min``.
    """

    def __init__(self, rate_per_min: float) -> None:
        self.rate_per_sec = max(0.0, rate_per_min) / 60.0
        self.capacity = max(1.0, min(rate_per_min, _MAX_BURST)) if rate_per_min > 0 else 0.0
        self._tokens = self.capacity
        self._last = time.monotonic()
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.rate_per_sec > 0

    def acquire(self) -> None:
        if not self.enabled:
            return
        while True:
            with self._lock:
                now = time.monotonic()
                elapsed = now - self._last
                self._last = now
                self._tokens = min(self.capacity, self._tokens + elapsed * self.rate_per_sec)
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                # Time until the next whole token is available.
                deficit = 1.0 - self._tokens
                wait = deficit / self.rate_per_sec
            time.sleep(min(wait, 1.0))


def run_pool(
    items: Sequence[T],
    worker: Callable[[T], R],
    *,
    concurrency: int = 4,
    rate_per_min: float = 0.0,
    on_done: Callable[[T, R | None, BaseException | None], None] | None = None,
) -> list[tuple[T, R | None, BaseException | None]]:
    """Run ``worker(item)`` across a bounded thread pool with optional rate
    limiting.

    A worker exception is captured (not raised) so one bad item never kills the
    batch — it surfaces as the third tuple element and to ``on_done``. Results
    preserve input order. ``on_done`` is invoked from the main thread as futures
    complete, making it safe to update UI state.
    """
    if not items:
        return []

    limiter = RateLimiter(rate_per_min)
    results: list[tuple[T, R | None, BaseException | None]] = []
    workers = max(1, min(concurrency, len(items)))

    def _guarded(item: T) -> R:
        limiter.acquire()
        return worker(item)

    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="rs-bulk") as pool:
        futures: dict[Future, tuple[int, T]] = {}
        for idx, item in enumerate(items):
            fut = pool.submit(_guarded, item)
            futures[fut] = (idx, item)

        collected: list[tuple[int, T, R | None, BaseException | None]] = []
        from concurrent.futures import as_completed

        for fut in as_completed(futures):
            idx, item = futures[fut]
            value: R | None = None
            err: BaseException | None = None
            try:
                value = fut.result()
            except BaseException as exc:  # noqa: BLE001 — isolate per-item failure
                err = exc
            collected.append((idx, item, value, err))
            if on_done is not None:
                on_done(item, value, err)

        collected.sort(key=lambda t: t[0])
        results = [(item, value, err) for _, item, value, err in collected]

    return results


def chunked(seq: Iterable[T], size: int) -> Iterable[list[T]]:
    """Yield successive ``size``-length chunks from ``seq``."""
    batch: list[T] = []
    for el in seq:
        batch.append(el)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch
