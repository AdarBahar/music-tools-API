"""A stem request that waits for a slot: metrics, a client that leaves, disk space."""

import asyncio
import threading
from collections import namedtuple

import httpx
import pytest

import main
from app.core.config import settings
from app.core.memory_management import ConcurrentOperationLimiter
from app.services import stem_service
from test_stems import WAV, FakeDemucs

pytest.importorskip("prometheus_client")
from prometheus_client import REGISTRY  # noqa: E402

URL = "http://test/api/v1/separate-stems"


class SlowDemucs(FakeDemucs):
    """Each run stops until the test sets `finish`."""
    runs = 0
    started = threading.Event()
    finish = threading.Event()

    def communicate(self, timeout=None):
        SlowDemucs.runs += 1
        self.started.set()
        self.finish.wait(10)
        return super().communicate(timeout)


@pytest.fixture(autouse=True)
def one_slot(client, monkeypatch):  # `client` starts the app, which starts the metrics
    SlowDemucs.runs = 0
    SlowDemucs.started = threading.Event()
    SlowDemucs.finish = threading.Event()
    FakeDemucs.fail = False
    monkeypatch.setattr(stem_service.subprocess, "Popen", SlowDemucs)
    monkeypatch.setattr(stem_service, "operation_limiter", ConcurrentOperationLimiter())
    monkeypatch.setattr(settings, "MAX_CONCURRENT_OPERATIONS", 1)
    monkeypatch.setattr(settings, "OPERATION_WAIT_SECONDS", 5)
    yield
    SlowDemucs.finish.set()


def _metric(name, **labels):
    return REGISTRY.get_sample_value(name, labels) or 0


def _active():
    return _metric("api_active_operations", operation_type="stem_separation")


def _durations():
    return _metric("api_processing_duration_seconds_count", operation_type="stem_separation")


def _request(auth):
    return httpx.Request("POST", URL, headers=auth, files={"file": ("a.wav", WAV, "audio/wav")},
                         data={"output_format": "wav"})


async def _send(auth):
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, timeout=20) as client:
        return await client.send(_request(auth))


async def _send_and_leave(auth, leave):
    """Send a full request. The client disconnects when `leave` is set."""
    request = _request(auth)
    messages = [{"type": "http.request", "body": request.read(), "more_body": False}]
    sent = []

    async def receive():
        if messages:
            return messages.pop()
        await leave.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    await main.app({
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "http", "path": "/api/v1/separate-stems", "query_string": b"", "root_path": "",
        "raw_path": b"/api/v1/separate-stems",
        "headers": [(k.lower(), v) for k, v in request.headers.raw],
        "client": ("127.0.0.1", 1234), "server": ("test", 80),
    }, receive, send)
    return sent


async def _until_first_job_runs():
    assert await asyncio.to_thread(SlowDemucs.started.wait, 5)


def test_the_wait_is_not_processing_time(auth):
    active_before = _active()

    async def run():
        first = asyncio.create_task(_send(auth))
        await _until_first_job_runs()
        second = asyncio.create_task(_send(auth))
        await asyncio.sleep(1)
        active = _active() - active_before
        SlowDemucs.finish.set()
        return active, await first, await second

    active, first, second = asyncio.run(run())
    assert active == 1
    assert first.status_code == second.status_code == 200
    assert first.json()["processing_time_seconds"] >= 0.9
    assert second.json()["processing_time_seconds"] < 0.8
    assert _active() == active_before


def test_a_refused_request_is_an_error_but_has_no_duration(auth, monkeypatch):
    monkeypatch.setattr(settings, "MAX_CONCURRENT_OPERATIONS", 0)
    monkeypatch.setattr(settings, "OPERATION_WAIT_SECONDS", 0.1)
    labels = {"endpoint": "stem_separation", "error_type": "OperationLimitError"}
    errors, durations = _metric("api_errors_total", **labels), _durations()
    assert asyncio.run(_send(auth)).status_code == 503
    assert _metric("api_errors_total", **labels) == errors + 1
    assert _durations() == durations


def test_a_client_that_leaves_during_the_wait_starts_no_job(auth):
    async def run():
        first = asyncio.create_task(_send(auth))
        await _until_first_job_runs()
        leave = asyncio.Event()
        second = asyncio.create_task(_send_and_leave(auth, leave))
        await asyncio.sleep(0.3)
        leave.set()
        await asyncio.sleep(0.1)
        SlowDemucs.finish.set()
        await first
        await second
        return await _send(auth)  # the slot is free again

    assert asyncio.run(run()).status_code == 200
    assert SlowDemucs.runs == 2


def test_temp_space_of_the_active_job_does_not_refuse_a_waiting_request(auth, monkeypatch):
    usage = namedtuple("usage", "total used free")

    def disk_usage(path):
        busy = str(path) == str(settings.TEMP_DIR) and not SlowDemucs.finish.is_set()
        return usage(10**12, 0, 0 if busy and SlowDemucs.runs else 10**12)

    monkeypatch.setattr(stem_service.shutil, "disk_usage", disk_usage)
    monkeypatch.setattr(stem_service.StemSeparationService, "_estimate_required_temp_bytes",
                        lambda self, path, stems: 1000)

    async def run():
        first = asyncio.create_task(_send(auth))
        await _until_first_job_runs()
        second = asyncio.create_task(_send(auth))
        await asyncio.sleep(0.3)
        SlowDemucs.finish.set()
        return await first, await second

    assert [r.status_code for r in asyncio.run(run())] == [200, 200]


def test_output_disk_that_fills_during_the_wait_gives_507_and_starts_no_job(auth, monkeypatch):
    usage = namedtuple("usage", "total used free")

    def disk_usage(path):
        full = str(path) == str(settings.OUTPUT_DIR) and SlowDemucs.runs
        return usage(10**12, 0, 0 if full else 10**12)

    monkeypatch.setattr(stem_service.shutil, "disk_usage", disk_usage)

    async def run():
        first = asyncio.create_task(_send(auth))
        second = asyncio.create_task(_send(auth))
        await _until_first_job_runs()
        await asyncio.sleep(0.3)
        SlowDemucs.finish.set()
        return await first, await second

    assert sorted(r.status_code for r in asyncio.run(run())) == [200, 507]
    assert SlowDemucs.runs == 1
