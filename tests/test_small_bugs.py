"""Fixes for the small bugs of issue #16 and the startup warnings."""

import asyncio
import os
import subprocess
import sys
import uuid
from collections import namedtuple
from pathlib import Path

import pytest
import redis.asyncio
from prometheus_client import REGISTRY

import main
from app.core import auth as auth_module
from app.core.config import Settings, settings
from app.services import stem_service, youtube_service

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("change", [str.upper, lambda i: i.replace("-", "")])
def test_other_forms_of_an_id_give_the_clean_name(client, auth, out_dir, change):
    file_id = str(uuid.uuid4())
    (out_dir / f"{file_id} - Song.mp3").write_bytes(b"x")
    path = f"/api/v1/download/{change(file_id)}"
    assert client.get(f"{path}/info", headers=auth).json()["filename"] == "Song.mp3"
    assert 'filename="Song.mp3"' in client.get(path, headers=auth).headers["content-disposition"]


def test_created_at_is_the_modification_time(client, auth, out_dir):
    file_id = str(uuid.uuid4())
    stored = out_dir / f"{file_id} - Song.mp3"
    stored.write_bytes(b"x")
    os.utime(stored, (1634566290, 1634566290))
    r = client.get(f"/api/v1/download/{file_id}/info", headers=auth)
    assert r.json()["created_at"] == "2021-10-18T14:11:30Z"


def test_yt_dlp_does_not_change_the_file_time(monkeypatch):
    seen = {}

    def stop(opts):
        seen.update(opts)
        raise RuntimeError

    monkeypatch.setattr(youtube_service.yt_dlp, "YoutubeDL", stop)
    youtube_service.YouTubeService().download_audio("https://youtu.be/abc")
    assert seen["updatetime"] is False


def test_stem_urls_are_encoded_and_work(client, auth, out_dir, monkeypatch):
    job = str(uuid.uuid4())
    name = "שיר one - vocals.mp3"
    (out_dir / job).mkdir()
    (out_dir / job / name).write_bytes(b"x")

    async def done(self, **kwargs):
        return {"success": True, "job_id": job, "processing_time_seconds": 1.0,
                "stem_files": {"vocals": str(out_dir / job / name)}}

    monkeypatch.setattr(stem_service.StemSeparationService, "separate_stems", done)
    r = client.post("/api/v1/separate-stems", headers=auth,
                    files={"file": ("a.wav", b"RIFF\x24\x00\x00\x00WAVE" + b"\x00" * 64, "audio/wav")})
    url = r.json()["stems"]["vocals"]
    assert url.isascii() and " " not in url
    assert client.get(url, headers=auth).content == b"x"


class FakeRedis:
    closed = False
    options = {}

    async def ping(self):
        raise ConnectionError("no redis")

    async def close(self):
        FakeRedis.closed = True


@pytest.fixture
def no_redis(monkeypatch):
    def from_url(url, **options):
        FakeRedis.options = options
        return FakeRedis()

    FakeRedis.closed = False
    monkeypatch.setattr(redis.asyncio, "from_url", from_url)
    usage = namedtuple("U", "total used free")
    monkeypatch.setattr("shutil.disk_usage", lambda p: usage(100 << 30, 10 << 30, 90 << 30))


def _memory(monkeypatch, percent):
    monkeypatch.setattr("psutil.virtual_memory", lambda: namedtuple("M", "percent")(percent))


@pytest.mark.parametrize("memory_percent", [10, 99])
def test_health_is_degraded_without_redis(client, auth, no_redis, monkeypatch, memory_percent):
    _memory(monkeypatch, memory_percent)
    r = client.get("/health", headers=auth)
    assert (r.status_code, r.json()["status"]) == (200, "degraded")
    assert r.json()["checks"]["redis"]["status"] == "unhealthy"
    assert FakeRedis.closed
    assert FakeRedis.options["socket_timeout"] and FakeRedis.options["socket_connect_timeout"]


def test_health_is_unhealthy_without_redis_and_disk(client, no_redis, monkeypatch):
    usage = namedtuple("U", "total used free")
    monkeypatch.setattr("shutil.disk_usage", lambda p: usage(10, 10, 0))
    assert client.get("/health").status_code == 503


def test_middleware_timeout_is_in_the_metrics(client, auth, monkeypatch):
    async def slow(*args):
        await asyncio.sleep(5)

    def timeouts():
        # The endpoint label is different in FastAPI versions, so do not compare it.
        return sum(s.value for m in REGISTRY.collect() for s in m.samples
                   if s.name == "api_requests_total" and s.labels["status"] == "504")

    monkeypatch.setattr(main, "request_timeout", lambda path: 0.05)
    monkeypatch.setattr("app.api.routes.downloads.run_in_threadpool", slow)
    before = timeouts()
    assert client.get("/api/v1/stats", headers=auth).status_code == 504
    assert timeouts() == before + 1


def test_security_log_lines_are_printed_one_time():
    """python main.py loads the file as __main__, and Uvicorn imports it again as main."""
    code = (
        "import logging, runpy, uvicorn\n"
        "uvicorn.run = lambda *a, **k: __import__('main')\n"
        "runpy.run_path('main.py', run_name='__main__')\n"
        "logging.getLogger('security').warning('one-line')\n"
    )
    result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert (result.stdout + result.stderr).count("one-line") == 1


def test_changed_key_header_is_used_everywhere():
    """The header name is read at import, so use a new process."""
    code = (
        "from fastapi.testclient import TestClient; import main; c = TestClient(main.app)\n"
        "for path in ('/api/v1/models', '/api/v1/stats'):\n"
        "    assert c.get(path, headers={'X-Other': 'test-key'}).status_code == 200, path\n"
        "    r = c.get(path, headers={'X-API-Key': 'test-key'})\n"
        "    assert r.status_code == 401 and 'X-Other' in r.text, path\n"
        "r = c.options('/api/v1/stats', headers={'Origin': 'http://localhost:3000',\n"
        "    'Access-Control-Request-Method': 'GET', 'Access-Control-Request-Headers': 'X-Other'})\n"
        "assert r.status_code == 200, r.text\n"
    )
    result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                            env={**os.environ, "API_KEY_HEADER": "X-Other"})
    assert result.returncode == 0, result.stderr


def test_nginx_root_and_body_size():
    config = (ROOT / "nginx.conf").read_text()
    assert "302 /api/v1" not in config
    assert "client_max_body_size 102M;" in config


@pytest.mark.parametrize("required,keys,host,text", [
    (False, "", "0.0.0.0", "OFF"),
    (False, "k", "192.0.2.1", "OFF"),
    (False, "", "example.org", "OFF"),
    (False, "", "127.0.0.1", None),
    (False, "", "localhost", None),
    (False, "", "::1", None),
    (True, "", "127.0.0.1", "VALID_API_KEYS is empty"),
    (True, "k", "0.0.0.0", None),
])
def test_startup_warnings(monkeypatch, required, keys, host, text):
    monkeypatch.setattr(settings, "REQUIRE_API_KEY", required)
    monkeypatch.setattr(settings, "VALID_API_KEYS", keys)
    monkeypatch.setattr(settings, "API_HOST", host)
    warnings = auth_module.startup_warnings()
    assert len(warnings) == (1 if text else 0)
    assert text is None or text in warnings[0]


def test_unknown_names_in_the_model_allowlist_permit_no_model(monkeypatch):
    assert Settings(DEMUCS_MODELS_ALLOWLIST="htdemux").supported_demucs_models_list == []
    assert Settings(DEMUCS_MODELS_ALLOWLIST="htdemucs,x").supported_demucs_models_list == ["htdemucs"]
    monkeypatch.setattr(settings, "DEMUCS_MODELS_ALLOWLIST", "htdemux")
    assert any("DEMUCS_MODELS_ALLOWLIST" in w for w in auth_module.startup_warnings())


def test_env_example_requires_a_key():
    assert "\nREQUIRE_API_KEY=true\nVALID" in (ROOT / ".env.example").read_text().replace(
        "# Comma-separated list of valid API keys (generate strong keys for production)\n"
        "# Example: VALID_API_KEYS=your-secret-api-key-1,your-secret-api-key-2\n", "")
