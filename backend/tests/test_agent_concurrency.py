from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock, Event

import pytest

from backend.app.agents.concurrency import RequestLimiter
from backend.app.agents.observability import ResearchCancelled, RunControl


@pytest.mark.parametrize("limit", [0, -1, True, 1.5])
def test_invalid_limit(limit):
    with pytest.raises(ValueError):
        RequestLimiter(limit)


def test_concurrent_requests_are_serialized():
    limiter = RequestLimiter(1)

    barrier = Barrier(2, timeout=5)
    lock = Lock()
    active = 0
    peak = 0

    def request():
        nonlocal active, peak

        barrier.wait()

        with limiter.acquire(timeout=5):
            with lock:
                active += 1
                peak = max(peak, active)

            try:
                Event().wait(0.1)
            finally:
                with lock:
                    active -= 1

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(request)
            for _ in range(2)
        ]

        for future in futures:
            future.result(timeout=10)

    assert peak == 1
    assert active == 0


def test_parallel_requests_allowed_with_higher_limit():
    limiter = RequestLimiter(2)
    barrier = Barrier(2, timeout=5)

    def request():
        with limiter.acquire(timeout=5):
            barrier.wait()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(request)
            for _ in range(2)
        ]

        for future in futures:
            future.result(timeout=10)


def test_queue_timeout():
    limiter = RequestLimiter(1)

    with limiter.acquire(timeout=5):
        with pytest.raises(
            TimeoutError,
            match="REQUEST_QUEUE_TIMEOUT",
        ):
            with limiter.acquire(timeout=0.05):
                pytest.fail("Unexpected permission")


def test_cancelled_waiter_exits_while_another_network_call_keeps_its_permit():
    limiter = RequestLimiter()
    control = RunControl(lambda _: None)
    entered = Event()

    def checkpoint():
        entered.set()
        control.checkpoint()

    def wait_for_permit():
        with limiter.acquire(timeout=5, checkpoint=checkpoint):
            pytest.fail("Cancelled waiter must not get a permit")

    with ThreadPoolExecutor(1) as pool, limiter.acquire(timeout=5):
        waiter = pool.submit(wait_for_permit)
        assert entered.wait(1)
        control.cancelled.set()
        with pytest.raises(ResearchCancelled):
            waiter.result(timeout=2)
        with pytest.raises(TimeoutError), limiter.acquire(timeout=0.01):
            pytest.fail("The original permit must still be held")

    with limiter.acquire(timeout=1) as remaining:
        assert remaining > 0


def test_permission_released_after_exception():
    limiter = RequestLimiter(1)

    with pytest.raises(RuntimeError):
        with limiter.acquire(timeout=1):
            raise RuntimeError("Synthetic failure")

    with limiter.acquire(timeout=1) as remaining:
        assert remaining > 0


def test_remaining_time_budget():
    limiter = RequestLimiter(1)

    with limiter.acquire(timeout=2) as remaining:
        assert 0 < remaining <= 2


def test_exhausted_budget():
    limiter = RequestLimiter(1)

    with pytest.raises(
        TimeoutError,
        match="REQUEST_BUDGET_EXHAUSTED",
    ):
        with limiter.acquire(timeout=0):
            pytest.fail("Unexpected permission")
