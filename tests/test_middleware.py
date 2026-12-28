"""The two ASGI middleware classes."""

import asyncio
import threading
import time
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from app.core import middleware
from app.core.memory_management import ConcurrentOperationLimiter
from app.core.middleware import ObservabilityMiddleware, TimeoutMiddleware


def _count(endpoint, status, method="GET"):
    return REGISTRY.get_sample_value("api_requests_total", {
        "method": method, "endpoint": endpoint, "status": status}) or 0


async def _call(app, path="/x"):
    """Run one request and return the messages, each with its arrival time."""
    sent, start = [], time.monotonic()

    async def receive():
        await asyncio.sleep(60)

    async def send(message):
        sent.append((time.monotonic() - start, message))

    await app({"type": "http", "method": "GET", "path": path, "headers": [],
               "query_string": b"", "client": ("192.0.2.1", 1)}, receive, send)
    return sent


@pytest.fixture
def short_limit(monkeypatch):
    monkeypatch.setattr(middleware, "request_timeout", lambda path: 0.05)


def test_the_504_does_not_wait_for_a_worker_thread(short_limit):
    release = threading.Event()

    async def app(scope, receive, send):
        from starlette.concurrency import run_in_threadpool
        await run_in_threadpool(release.wait, 1)

    sent = asyncio.run(_call(TimeoutMiddleware(app)))
    assert [m["type"] for _, m in sent] == ["http.response.start", "http.response.body"]
    assert sent[0][1]["status"] == 504
    assert sent[-1][0] < 0.5


def test_a_slow_download_is_not_stopped_after_its_start(short_limit):
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await asyncio.sleep(0.2)
        await send({"type": "http.response.body", "body": b"end"})

    sent = asyncio.run(_call(TimeoutMiddleware(app)))
    assert sent[0][1]["status"] == 200
    assert sent[-1][1]["body"] == b"end"


@pytest.mark.parametrize("late", ["response", "error"])
def test_a_late_result_does_not_reach_the_client(short_limit, late):
    async def app(scope, receive, send):
        await asyncio.sleep(0.2)
        if late == "error":
            raise RuntimeError("late")
        await send({"type": "http.response.start", "status": 200, "headers": []})

    sent = asyncio.run(_call(TimeoutMiddleware(app)))
    assert [m.get("status") for _, m in sent] == [504, None]


def test_the_timeout_keeps_the_slot_while_the_work_runs(short_limit):
    """A free slot starts a second Demucs next to the one that still runs."""
    limiter = ConcurrentOperationLimiter()
    active = []

    async def app(scope, receive, send):
        async with limiter.acquire_operation_slot("job", 0):
            await asyncio.to_thread(time.sleep, 0.3)
            active.append(limiter.active_operations)

    async def run():
        request = asyncio.create_task(_call(TimeoutMiddleware(app)))
        await asyncio.sleep(0.15)  # after the 504, before the end of the work
        active.append(limiter.active_operations)
        return await request

    sent = asyncio.run(run())
    assert sent[0][1]["status"] == 504
    assert active == [1, 1]
    assert limiter.active_operations == 0


def test_an_error_before_the_limit_is_raised():
    async def app(scope, receive, send):
        raise RuntimeError("x")

    with pytest.raises(RuntimeError):
        asyncio.run(_call(TimeoutMiddleware(app)))


def test_metric_labels_are_route_templates(client, auth):
    file_id = str(uuid.uuid4())
    before = _count("/download/{file_id}", "404")
    client.get(f"/api/v1/download/{file_id}", headers=auth)
    assert _count("/download/{file_id}", "404") == before + 1

    template = "/download/{job_id}/{filename}"
    before = _count(template, "404")
    client.get(f"/api/v1/download/{file_id}/a%20b.mp3", headers=auth)
    assert _count(template, "404") == before + 1

    before = _count("unmatched", "404")
    client.get(f"/{file_id}")
    assert _count("unmatched", "404") == before + 1


def test_an_unhandled_error_is_one_500_in_the_metrics(client):
    app = FastAPI()
    app.add_middleware(ObservabilityMiddleware)

    @app.get("/broken")
    def broken():
        raise RuntimeError("x")

    before = _count("/broken", "500")
    assert TestClient(app, raise_server_exceptions=False).get("/broken").status_code == 500
    assert _count("/broken", "500") == before + 1


def test_a_401_is_a_security_event(client, monkeypatch):
    events = []

    async def record(request, event, details):
        events.append((event, details["method"]))

    monkeypatch.setattr(middleware, "log_security_event", record)
    assert client.get("/api/v1/stats").status_code == 401
    assert events == [("authentication_failure", "GET")]
