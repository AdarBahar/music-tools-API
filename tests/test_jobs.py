"""The queue: POST /jobs/separate-stems and GET /jobs/{job_id}."""

import json
import threading
import time
import uuid
from pathlib import Path

import psutil
import pytest

from app.core import jobs
from app.core.config import settings
from app.core.demucs_worker import DemucsError
from app.core.memory_management import ConcurrentOperationLimiter
from app.core.request_id import HEADER, request_id
from app.services import stem_service
from test_stems import WAV, FakeDemucs


class HeldDemucs(FakeDemucs):
    """Reports 50 % and then waits for `finish`. Keeps the order and the request IDs."""

    def __init__(self):
        self.started, self.finish = threading.Event(), threading.Event()
        self.ids = []

    def separate(self, audio, model, output, timeout, on_progress=None):
        self.ids.append(request_id.get())
        if on_progress:
            on_progress(0.5)
        self.started.set()
        self.finish.wait(10)
        super().separate(audio, model, output, timeout)


@pytest.fixture
def demucs(client, monkeypatch):
    FakeDemucs.fail = False
    fake = HeldDemucs()
    monkeypatch.setattr(stem_service, "demucs_workers", fake)
    monkeypatch.setattr(stem_service, "operation_limiter", ConcurrentOperationLimiter())
    monkeypatch.setattr(settings, "OPERATION_WAIT_SECONDS", 0.1)
    yield fake
    fake.finish.set()


@pytest.fixture
def add(client, auth, demucs):
    added = []

    def post(headers=None, name="a.wav", data=WAV, **form):
        r = client.post("/api/v1/jobs/separate-stems", headers={**auth, **(headers or {})},
                        files={"file": (name, data, "audio/wav")}, data={"output_format": "wav", **form})
        if r.status_code == 202:
            added.append(r.json()["status_url"])
        return r

    yield post
    demucs.finish.set()
    for url in added:
        _wait(client, auth, url)


def _wait(client, auth, url, statuses=("completed", "failed")):
    end = time.monotonic() + 10
    while time.monotonic() < end:
        # The rate limit counts each request, so the tests read the state directly.
        job = jobs.read_job(url.rsplit("/", 1)[1])
        if job["status"] in statuses:
            return client.get(url, headers=auth).json()
        time.sleep(0.02)
    raise AssertionError(job)


def test_a_job_runs_and_gives_the_download_links(client, auth, demucs, add):
    r = add(stems="vocals,bass")
    assert r.status_code == 202
    job = r.json()
    assert (job["status"], job["progress"]) == ("queued", 0)
    assert demucs.started.wait(5)
    running = client.get(job["status_url"], headers=auth).json()
    assert (running["status"], running["progress"]) == ("running", 0.5)
    assert "owner" not in running and running["result"] is None

    demucs.finish.set()
    done = _wait(client, auth, job["status_url"])
    assert (done["status"], done["progress"]) == ("completed", 1)
    assert done["result"]["stems"]["drums"] is None
    assert client.get(done["result"]["stems"]["bass"], headers=auth).status_code == 200


def test_jobs_run_in_their_order_with_their_request_ids(client, auth, demucs, add):
    urls = [add({HEADER: f"r{i}"}).json()["status_url"] for i in range(3)]
    assert demucs.started.wait(5)
    time.sleep(0.3)  # more than OPERATION_WAIT_SECONDS
    assert jobs.read_job(urls[1].rsplit("/", 1)[1])["status"] == "queued"
    demucs.finish.set()
    assert [_wait(client, auth, u)["status"] for u in urls] == ["completed"] * 3
    assert demucs.ids == ["r0", "r1", "r2"]


def test_a_full_queue_gives_503_and_keeps_no_file(demucs, add, monkeypatch):
    monkeypatch.setattr(settings, "MAX_QUEUED_JOBS", 1)
    add()
    assert demucs.started.wait(5)
    assert add().status_code == 202
    before = set(settings.TEMP_DIR.iterdir())
    r = add()
    assert (r.status_code, r.headers["retry-after"]) == (503, "60")
    assert set(settings.TEMP_DIR.iterdir()) == before


def test_a_failed_job_shows_an_error_without_server_paths(client, auth, demucs, add, monkeypatch):
    def fail(*args, **kwargs):
        raise DemucsError("/secret/path")

    monkeypatch.setattr(demucs, "separate", fail)
    before = set(settings.TEMP_DIR.iterdir())
    job = _wait(client, auth, add().json()["status_url"])
    assert (job["status"], job["status_code"]) == ("failed", 500)
    assert "secret" not in json.dumps(job)
    assert set(settings.TEMP_DIR.iterdir()) == before


def test_an_unexpected_error_does_not_stop_the_queue(client, auth, demucs, add, monkeypatch):
    async def broken(self, **kwargs):
        raise RuntimeError("/secret/path")

    with monkeypatch.context() as m:
        m.setattr(stem_service.StemSeparationService, "separate_stems", broken)
        job = _wait(client, auth, add().json()["status_url"])
    assert (job["status"], job["error"]) == ("failed", "Internal server error")
    demucs.finish.set()
    assert _wait(client, auth, add().json()["status_url"])["status"] == "completed"


@pytest.mark.parametrize("form,data", [
    ({"model": "x"}, WAV), ({"output_format": "x"}, WAV), ({"stems": "x"}, WAV), ({}, b"MZ" + b"x" * 60)])
def test_a_bad_request_gives_400_immediately(demucs, add, form, data):
    assert add(data=data, **form).status_code == 400


def test_the_routes_need_a_key(client):
    assert client.post("/api/v1/jobs/separate-stems").status_code == 401
    assert client.get(f"/api/v1/jobs/{uuid.uuid4()}").status_code == 401


@pytest.mark.parametrize("job_id,status", [(str(uuid.uuid4()), 404), ("..%2Fx", 404), ("x", 422)])
def test_an_unknown_job(client, auth, job_id, status):
    assert client.get(f"/api/v1/jobs/{job_id}", headers=auth).status_code == status


@pytest.mark.parametrize("change", ["host", "start time", "process"])
def test_a_job_of_a_server_that_is_gone_is_failed(client, auth, change):
    host, pid, started = jobs._this_process()
    owner = {"host": ["other", pid, started], "start time": [host, pid, started - 5],
             "process": [host, 2**22 + 7, started]}[change]
    job_id = str(uuid.uuid4())
    jobs._write({"job_id": job_id, "status": "running", "progress": 0.4,
                 "created_at": "2026-12-29T00:00:00+00:00", "owner": owner})
    job = client.get(f"/api/v1/jobs/{job_id}", headers=auth).json()
    assert (job["status"], job["status_code"]) == ("failed", 503)


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="needs the /proc of Linux")
def test_a_change_of_the_system_clock_does_not_fail_a_job(monkeypatch):
    owner = jobs._this_process()
    real = psutil.Process.create_time
    monkeypatch.setattr(psutil.Process, "create_time", lambda self: real(self) + 3600)
    assert not jobs._owner_is_gone(owner)


def test_a_bad_upload_is_in_the_log(add, caplog):
    caplog.set_level("WARNING")
    add(model="x")
    assert "Bad request to POST /api/v1/jobs/separate-stems" in caplog.text


def test_the_stop_of_the_server_fails_the_waiting_jobs():
    import asyncio
    ended = []

    async def run():
        queue, release = jobs.JobQueue(), asyncio.Event()
        queue.start()

        async def work(store_progress):
            await release.wait()
            return {"status": "completed"}

        first, second = [await queue.add(work, lambda: ended.append(1)) for _ in range(2)]
        await asyncio.sleep(0.05)
        stop = asyncio.create_task(queue.stop())
        await asyncio.sleep(0.05)
        release.set()
        await stop
        return [jobs.read_job(j["job_id"])["status"] for j in (first, second)]

    assert asyncio.run(run()) == ["completed", "failed"]
    assert len(ended) == 2
