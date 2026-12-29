"""The request ID in the response header and in the log."""

import asyncio
import logging
import threading

import pytest
from fastapi.testclient import TestClient

import main
from app.core.middleware import RequestIDMiddleware
from app.core.request_id import HEADER, add_request_id_to_logs, request_id
from app.services import youtube_service


def test_each_response_has_its_own_id(client):
    first, second = (client.get("/").headers[HEADER] for _ in range(2))
    assert len(first) == 32 and first != second


def test_the_id_of_the_client_is_used(client):
    assert client.get("/", headers={HEADER: "job-7.a_B"}).headers[HEADER] == "job-7.a_B"


@pytest.mark.parametrize("value", ["", "a b", "x" * 65, "a\tb", 'a"b', "%0aFAKE"])
def test_an_unsafe_id_is_replaced(client, value):
    assert client.get("/", headers={HEADER: value}).headers[HEADER] != value


@pytest.mark.parametrize("path,status", [("/missing", 404), ("/api/v1/models", 401)])
def test_errors_have_the_id(client, path, status):
    r = client.get(path, headers={HEADER: "err"})
    assert (r.status_code, r.headers[HEADER]) == (status, "err")


def test_an_unhandled_error_has_the_id_and_no_details(client, monkeypatch):
    def broken(*args):
        raise RuntimeError("/secret/path")

    monkeypatch.setattr(main, "has_detail_access", broken)
    monkeypatch.setattr(main.settings, "ENABLE_RATE_LIMITING", False)
    r = TestClient(main.app, raise_server_exceptions=False).get("/health", headers={HEADER: "boom"})
    assert (r.status_code, r.text, r.headers[HEADER]) == (500, "Internal Server Error", "boom")


def test_a_browser_page_can_read_the_header(client):
    r = client.get("/", headers={"Origin": "http://localhost:3000"})
    assert HEADER in r.headers["access-control-expose-headers"]


def test_the_log_of_the_worker_thread_has_the_id(client, auth, monkeypatch, caplog):
    def download(self, **kwargs):
        logging.getLogger("worker").critical("in %s", threading.current_thread().name)
        return {"success": False, "error": "x"}

    monkeypatch.setattr(youtube_service.YouTubeService, "download_audio", download)
    client.post("/api/v1/youtube-to-mp3", json={"url": "https://youtu.be/abc"},
                headers={**auth, HEADER: "abc-1"})
    assert [r.request_id for r in caplog.records if r.name == "worker"] == ["abc-1"]
    assert request_id.get() == "-"


def test_requests_at_the_same_time_keep_their_ids():
    seen = {}

    async def app(scope, receive, send):
        before = request_id.get()
        await asyncio.sleep(0.02)
        seen[before] = request_id.get()

    async def call(value):
        await RequestIDMiddleware(app)(
            {"type": "http", "headers": [(b"x-request-id", value.encode())]}, None, None)

    async def run():
        await asyncio.gather(*(call(f"r{i}") for i in range(20)))

    asyncio.run(run())
    assert seen == {f"r{i}": f"r{i}" for i in range(20)}


def test_the_id_stays_for_the_log_line_of_an_unhandled_error():
    async def app(scope, receive, send):
        raise RuntimeError

    async def run():
        with pytest.raises(RuntimeError):
            await RequestIDMiddleware(app)({"type": "http", "headers": [(b"x-request-id", b"e1")]}, None, None)
        return request_id.get()  # Uvicorn writes the traceback here

    assert asyncio.run(run()) == "e1"


def test_the_lines_of_uvicorn_show_the_id_one_time():
    logger = logging.getLogger("uvicorn")
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    try:
        add_request_id_to_logs()
        add_request_id_to_logs()
        record = logging.getLogRecordFactory()("x", 20, "f", 1, "hello", (), None)
        assert handler.format(record) == "hello [-]"
    finally:
        logger.removeHandler(handler)
