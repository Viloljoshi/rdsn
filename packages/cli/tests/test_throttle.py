"""Throttle: rate limiting, bounded concurrency, per-item error isolation."""

import threading
import time

from radiantshield_cli.throttle import RateLimiter, chunked, run_pool


def test_rate_limiter_disabled_is_noop():
    rl = RateLimiter(0)
    assert not rl.enabled
    start = time.monotonic()
    for _ in range(50):
        rl.acquire()
    assert time.monotonic() - start < 0.5  # no blocking


def test_rate_limiter_throttles():
    rl = RateLimiter(120)  # 2/sec
    rl.acquire()  # drain initial burst token
    start = time.monotonic()
    # capacity ~2 then refills at 2/sec; 4 more acquisitions should take ~>0.5s
    for _ in range(4):
        rl.acquire()
    assert time.monotonic() - start >= 0.4


def test_run_pool_preserves_order_and_runs_all():
    results = run_pool([1, 2, 3, 4], lambda x: x * 10, concurrency=2)
    assert [r[0] for r in results] == [1, 2, 3, 4]
    assert [r[1] for r in results] == [10, 20, 30, 40]
    assert all(err is None for _, _, err in results)


def test_run_pool_isolates_failures():
    def worker(x):
        if x == 2:
            raise ValueError("bad")
        return x

    results = run_pool([1, 2, 3], worker, concurrency=3)
    by_item = {item: (val, err) for item, val, err in results}
    assert by_item[1] == (1, None)
    assert by_item[3] == (3, None)
    assert by_item[2][0] is None
    assert isinstance(by_item[2][1], ValueError)


def test_run_pool_respects_concurrency_cap():
    active = 0
    peak = 0
    lock = threading.Lock()

    def worker(_x):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return _x

    run_pool(list(range(10)), worker, concurrency=3)
    assert peak <= 3


def test_on_done_called_per_item():
    seen = []
    run_pool([1, 2, 3], lambda x: x, concurrency=2,
             on_done=lambda item, val, err: seen.append(item))
    assert sorted(seen) == [1, 2, 3]


def test_chunked():
    assert list(chunked([1, 2, 3, 4, 5], 2)) == [[1, 2], [3, 4], [5]]
