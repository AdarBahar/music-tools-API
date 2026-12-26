"""Heavy work must not stop the event loop (a 3 second job gave a 3 second stall)."""

import asyncio
import time

import httpx
import pytest

import main
from app.api.routes import downloads
from app.services import youtube_service


def test_slow_download_does_not_block_loop(monkeypatch, auth):
    def slow(self, **kwargs):
        time.sleep(1.5)
        return {"success": False, "error": "x"}

    monkeypatch.setattr(youtube_service.YouTubeService, "download_audio", slow)

    async def run():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as ac:
            gaps = []

            async def ticker():
                last = time.time()
                for _ in range(20):
                    await asyncio.sleep(0.1)
                    now = time.time()
                    gaps.append(now - last)
                    last = now

            tick = asyncio.create_task(ticker())
            await asyncio.sleep(0.05)
            await ac.post("/api/v1/youtube-to-mp3",
                          json={"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"}, headers=auth)
            await tick
            return max(gaps)

    assert asyncio.run(run()) < 0.5


@pytest.mark.parametrize("method,path,name", [
    ("POST", "/api/v1/cleanup", "cleanup_all_directories"),
    ("GET", "/api/v1/stats", "get_directory_stats"),
])
def test_directory_walk_runs_outside_the_event_loop(client, auth, monkeypatch, method, path, name):
    real = getattr(downloads, name)
    in_loop = []

    def probe(*args):
        try:
            asyncio.get_running_loop()
            in_loop.append(True)
        except RuntimeError:
            in_loop.append(False)
        return real(*args)

    monkeypatch.setattr(downloads, name, probe)
    assert client.request(method, path, headers=auth).status_code == 200
    assert in_loop and not any(in_loop)
