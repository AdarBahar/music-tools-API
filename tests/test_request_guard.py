"""The key, the rate limit and the size are checked before the body is read."""

import asyncio

import pytest

import main
from app.core import request_guard
from app.core.config import settings

BOUNDARY = "x"
HEAD = (b'--x\r\nContent-Disposition: form-data; name="file"; filename="a.wav"\r\n'
        b"Content-Type: audio/wav\r\n\r\n")
CHUNK = b"\x00" * 65536


def _send(path, headers, chunks, content_type=f"multipart/form-data; boundary={BOUNDARY}"):
    """Send a request in chunks. Return the status and the bytes the app read."""
    read = 0
    status = None
    parts = iter(chunks)

    async def receive():
        nonlocal read
        body = next(parts, None)
        if body is None:
            return {"type": "http.request", "body": b"", "more_body": False}
        read += len(body)
        return {"type": "http.request", "body": body, "more_body": True}

    async def send(message):
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
        "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
        "root_path": "", "client": ("192.0.2.1", 1), "server": ("t", 80),
        "headers": [(b"content-type", content_type.encode())]
        + [(k.lower().encode(), v.encode()) for k, v in headers.items()],
    }
    asyncio.run(main.app(scope, receive, send))
    return status, read


def _upload():
    return [HEAD] + [CHUNK] * 64


@pytest.fixture
def small_limit(monkeypatch):
    monkeypatch.setattr(settings, "MAX_FILE_SIZE_MB", 1)
    monkeypatch.setattr(request_guard, "MULTIPART_OVERHEAD_BYTES", 0)


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong"}])
def test_upload_without_a_valid_key_is_not_read(client, headers):
    assert _send("/api/v1/separate-stems", headers, _upload()) == (401, 0)


def test_large_content_length_is_rejected_without_a_read(client, auth, small_limit):
    headers = {**auth, "Content-Length": str(5 * 1024 * 1024)}
    assert _send("/api/v1/separate-stems", headers, _upload()) == (413, 0)


def test_chunked_upload_stops_at_the_limit(client, auth, small_limit):
    status, read = _send("/api/v1/separate-stems", auth, _upload())
    assert status == 413
    assert read <= 1024 * 1024 + len(CHUNK)


def test_large_json_body_is_rejected(client, auth):
    status, read = _send("/api/v1/youtube-to-mp3", auth, [CHUNK] * 64, "application/json")
    assert status == 413
    assert read <= request_guard.JSON_BODY_LIMIT_BYTES + len(CHUNK)


def test_upload_over_the_rate_limit_is_not_read(client, auth):
    results = [_send("/api/v1/separate-stems", auth, [b"bad"]) for _ in range(4)]
    assert [status for status, _ in results] == [400, 400, 400, 429]
    assert results[-1][1] == 0


def test_one_request_counts_one_time(client, auth):
    codes = [client.post("/api/v1/youtube-to-mp3", headers=auth,
                         json={"url": "https://www.youtube.com/watch?v=a&zz=1"}).status_code
             for _ in range(4)]
    assert codes == [400, 400, 400, 429]
