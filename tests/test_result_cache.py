import asyncio
import os
import threading
import time

import pytest

from app.core.config import settings
from app.core.memory_management import ConcurrentOperationLimiter
from app.core.result_cache import DIRECTORY, find_result, save_result
from app.models.responses import VideoMetadata
from app.services import stem_service, youtube_service
from test_stem_wait import SlowDemucs, _send
from test_stems import WAV, FakeDemucs


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_RESULT_CACHE", True)
    monkeypatch.setattr(settings, "OUTPUT_DIR", tmp_path)


@pytest.fixture
def demucs_runs(monkeypatch):
    runs = []

    class CountedDemucs(FakeDemucs):
        def communicate(self, timeout=None):
            runs.append(self.cmd)
            return super().communicate(timeout)

    FakeDemucs.fail = False
    monkeypatch.setattr(stem_service.subprocess, "Popen", CountedDemucs)
    return runs


@pytest.fixture
def stems(client, auth, demucs_runs, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_HEAVY_OPERATIONS", "1000/minute")
    from app.core.rate_limit import limiter

    def post(name="a.wav", data=WAV, **form):
        limiter.reset()
        r = client.post("/api/v1/separate-stems", headers=auth, files={"file": (name, data, "audio/wav")},
                        data={"output_format": "wav", **form})
        assert r.status_code == 200, r.text
        return r.json()

    return post


def test_an_equal_request_returns_the_stored_stems(client, auth, stems, demucs_runs):
    first, second = stems(), stems()
    assert len(demucs_runs) == 1
    assert (first["cached"], second["cached"]) == (False, True)
    assert second["stems"] == first["stems"] and second["job_id"] == first["job_id"]
    assert client.get(second["stems"]["bass"], headers=auth).status_code == 200


@pytest.mark.parametrize("change", [
    {"data": WAV + b"x"}, {"name": "b.wav"}, {"model": "mdx_extra"}, {"output_format": "flac"}])
def test_a_different_request_is_a_new_job(stems, demucs_runs, monkeypatch, change):
    async def convert(self, source, target, fmt):
        with open(target, "wb") as f:
            f.write(b"x")
        return True

    monkeypatch.setattr(stem_service.StemSeparationService, "_convert_audio_format_async", convert)
    assert stems()["job_id"] != stems(**change)["job_id"]
    assert len(demucs_runs) == 2


def test_only_the_requested_stems_are_returned(stems, demucs_runs):
    stems(stems="vocals,bass")
    r = stems(stems="bass")
    assert r["cached"] and r["stems"]["bass"] and r["stems"]["vocals"] is None
    assert not stems()["cached"]  # the first job has no drums
    assert len(demucs_runs) == 2


def test_a_removed_file_starts_a_new_job(stems, demucs_runs):
    stems()
    next(settings.OUTPUT_DIR.rglob("*bass.wav")).unlink()
    assert not stems()["cached"]


def test_a_failed_job_is_not_stored(client, auth, stems):
    FakeDemucs.fail = True
    client.post("/api/v1/separate-stems", headers=auth, files={"file": ("a.wav", WAV, "audio/wav")})
    FakeDemucs.fail = False
    assert not stems()["cached"]


def test_the_cache_can_be_off(stems, monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_RESULT_CACHE", False)
    stems()
    assert not stems()["cached"]
    assert not (settings.OUTPUT_DIR / DIRECTORY).exists()


def test_two_equal_requests_at_the_same_time_run_one_job(auth, client, monkeypatch):
    SlowDemucs.runs, SlowDemucs.started, SlowDemucs.finish = 0, threading.Event(), threading.Event()
    FakeDemucs.fail = False
    monkeypatch.setattr(stem_service.subprocess, "Popen", SlowDemucs)
    monkeypatch.setattr(stem_service, "operation_limiter", ConcurrentOperationLimiter())

    async def run():
        first = asyncio.create_task(_send(auth))
        await asyncio.to_thread(SlowDemucs.started.wait, 5)
        second = asyncio.create_task(_send(auth))
        await asyncio.sleep(0.3)
        SlowDemucs.finish.set()
        return (await first).json(), (await second).json()

    first, second = asyncio.run(run())
    assert SlowDemucs.runs == 1
    assert (first["cached"], second["cached"]) == (False, True)


def _stored(age_hours=0):
    path = settings.OUTPUT_DIR / "file.mp3"
    path.write_bytes(b"x")
    stored_at = time.time() - age_hours * 3600
    os.utime(path, (stored_at, stored_at))
    save_result("k", {"audio": path})
    return path


def test_a_result_that_the_cleanup_removes_soon_is_not_returned(monkeypatch):
    monkeypatch.setattr(settings, "FILE_RETENTION_HOURS", 48)
    _stored(46)
    assert find_result("k")
    _stored(47.5)
    assert find_result("k") is None


def test_a_hit_changes_the_last_use_and_not_the_creation_time():
    path = _stored(10)
    before = path.stat()
    find_result("k")
    assert path.stat().st_mtime == before.st_mtime
    assert path.stat().st_atime > before.st_atime + 3600


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"files": 1, "data": 1}', "null"])
def test_a_damaged_entry_is_ignored(text):
    _stored()
    next((settings.OUTPUT_DIR / DIRECTORY).iterdir()).write_text(text)
    assert find_result("k") is None


def test_the_entries_are_not_in_the_statistics(client, auth):
    _stored()
    r = client.get("/api/v1/stats", headers=auth).json()
    assert r["directories"]["outputs"]["file_count"] == 1


class FakeYoutubeDL:
    downloads = 0

    def __init__(self, opts):
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def extract_info(self, url, download):
        return {"title": "Song: one", "duration": 5, "formats": []}

    def process_ie_result(self, info, download):
        FakeYoutubeDL.downloads += 1
        with open(self.opts["outtmpl"].replace("%(ext)s", self.opts["audioformat"]), "wb") as f:
            f.write(b"audio")


def test_a_video_is_downloaded_one_time(client, auth, monkeypatch):
    monkeypatch.setattr(youtube_service.yt_dlp, "YoutubeDL", FakeYoutubeDL)
    FakeYoutubeDL.downloads = 0

    def post(url, **options):
        r = client.post("/api/v1/youtube-to-mp3", json={"url": url, **options}, headers=auth)
        assert r.status_code == 200, r.text
        return r.json()

    first = post("https://youtu.be/abc?si=x")
    second = post("https://www.youtube.com/watch?v=abc&list=PL1")
    assert (first.pop("cached"), second.pop("cached")) == (False, True)
    assert first == second
    assert VideoMetadata(**second["metadata"]).title == "Song: one"
    assert client.get(second["download_url"], headers=auth).content == b"audio"
    assert not post("https://youtu.be/abc", audio_format="wav")["cached"]
    assert FakeYoutubeDL.downloads == 2
