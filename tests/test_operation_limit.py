"""The limit for heavy operations: wait for a slot, then refuse."""

import asyncio
import itertools
import re
import threading
import time
from pathlib import Path

import pytest

from app.core.config import Settings, settings
from app.core.memory_management import ConcurrentOperationLimiter, OperationLimitError
from app.core.middleware import SERVICE_TIMEOUT_GRACE, request_timeout

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def one_slot(monkeypatch):
    monkeypatch.setattr(settings, "MAX_CONCURRENT_OPERATIONS", 1)
    monkeypatch.setattr(settings, "OPERATION_WAIT_SECONDS", 2)


async def _job(limiter, log, name, seconds):
    async with limiter.acquire_operation_slot(name, 0):
        log.append((name, limiter.active_operations))
        await asyncio.sleep(seconds)


def test_default_is_one_operation(monkeypatch):
    monkeypatch.delenv("MAX_CONCURRENT_OPERATIONS", raising=False)
    assert Settings(_env_file=None).MAX_CONCURRENT_OPERATIONS == 1


def test_requests_wait_for_the_slot_and_never_overlap():
    async def run():
        limiter, log = ConcurrentOperationLimiter(), []
        await asyncio.gather(*(_job(limiter, log, str(i), 0.05) for i in range(4)))
        return limiter, log

    limiter, log = asyncio.run(run())
    assert sorted(name for name, _ in log) == ["0", "1", "2", "3"]
    assert {active for _, active in log} == {1}
    assert limiter.active_operations == 0


def test_request_is_refused_after_the_wait(monkeypatch):
    monkeypatch.setattr(settings, "OPERATION_WAIT_SECONDS", 0.2)

    async def run():
        limiter = ConcurrentOperationLimiter()
        first = asyncio.create_task(_job(limiter, [], "first", 0.6))
        await asyncio.sleep(0.05)
        start = time.monotonic()
        with pytest.raises(OperationLimitError):
            await _job(limiter, [], "second", 0)
        waited = time.monotonic() - start
        await first
        await _job(limiter, [], "third", 0)  # the slot is free again
        return waited, limiter.active_operations

    waited, active = asyncio.run(run())
    assert 0.15 < waited < 0.5
    assert active == 0


def test_cancelled_wait_does_not_use_a_slot():
    async def run():
        limiter = ConcurrentOperationLimiter()
        first = asyncio.create_task(_job(limiter, [], "first", 0.2))
        await asyncio.sleep(0.05)
        second = asyncio.create_task(_job(limiter, [], "second", 0))
        await asyncio.sleep(0.05)
        second.cancel()
        await asyncio.gather(second, return_exceptions=True)
        assert limiter.active_operations == 1
        await first
        await asyncio.wait_for(_job(limiter, [], "third", 0), 1)
        return limiter.active_operations

    assert asyncio.run(run()) == 0


def test_request_limits_leave_time_for_the_service_response(monkeypatch):
    monkeypatch.setattr(settings, "STEM_SEPARATION_TIMEOUT", 1800)
    monkeypatch.setattr(settings, "OPERATION_WAIT_SECONDS", 40)
    monkeypatch.setattr(settings, "YOUTUBE_DOWNLOAD_TIMEOUT", 600)
    assert request_timeout("/api/v1/separate-stems") == 1800 + 40 + 30
    assert request_timeout("/api/v1/youtube-to-mp3") == 600 + 30
    assert request_timeout("/api/v1/youtube-info") == 600


def test_nginx_waits_longer_than_the_api():
    limits = re.findall(r"proxy_read_timeout (\d+)s;", (ROOT / "nginx.conf").read_text())
    defaults = Settings(_env_file=None)
    api_limit = (defaults.STEM_SEPARATION_TIMEOUT + defaults.OPERATION_WAIT_SECONDS
                 + SERVICE_TIMEOUT_GRACE)
    assert limits and all(int(limit) > api_limit for limit in limits)


def test_cancellation_at_the_end_of_the_wait_does_not_lock_the_limiter(monkeypatch):
    """asyncio.wait_for can keep the lock in this case before Python 3.12."""
    monkeypatch.setattr(settings, "OPERATION_WAIT_SECONDS", 0.01)

    async def limiter_is_free_after(steps, victim, release):
        """Cancel one of three waiting jobs, `steps` loop steps after the wait ends."""
        limiter, loop, finish = ConcurrentOperationLimiter(), asyncio.get_running_loop(), asyncio.Event()

        async def active_job():
            async with limiter.acquire_operation_slot("active", 0):
                await finish.wait()

        def cancel(steps_left):
            if steps_left:
                loop.call_soon(cancel, steps_left - 1)
            else:
                waiting[victim].cancel()

        active = asyncio.create_task(active_job())
        await asyncio.sleep(0)
        waiting = [asyncio.create_task(_job(limiter, [], "waiting", 0)) for _ in range(3)]
        for _ in range(10):  # all three jobs wait for the slot now
            await asyncio.sleep(0)
        if release:
            loop.call_later(0.001, finish.set)
        loop.call_later(0.012, cancel, steps)
        # Block the loop until all timers are due. They then run in a fixed order,
        # also on a busy computer.
        time.sleep(0.015)
        _, pending = await asyncio.wait(waiting, timeout=1)
        finish.set()
        _, active_pending = await asyncio.wait([active], timeout=1)
        return not (pending or active_pending or limiter.active_operations
                    or limiter.slot_released.locked())

    async def run():
        for case in itertools.product(range(6), range(3), (False, True)):
            if not await limiter_is_free_after(*case):
                results.append(f"locked: steps, victim, release = {case}")
                return
        results.append("ok")

    # A locked limiter also stops asyncio.run() from ending. In a daemon thread, the
    # test fails and does not hang.
    results = []
    thread = threading.Thread(target=lambda: asyncio.run(run()), daemon=True)
    thread.start()
    thread.join(30)
    assert results == ["ok"]
