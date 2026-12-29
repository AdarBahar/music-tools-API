"""The real worker process with a small "demucs" package."""

import subprocess
import sys
import time

import psutil
import pytest

from app.core.config import settings
from app.core.demucs_process import progress_of
from app.core.demucs_worker import DemucsError, DemucsWorkers
from app.core.request_id import add_request_id_to_logs, request_id

API = '''
import os, sys, time
from pathlib import Path

LOADS = 0

class Audio(str):
    """Writes a line when Python frees it."""
    def __del__(self):
        with open(os.environ["FREED"], "a") as f:
            f.write(self + "\\n")

class Separator:
    samplerate = 44100

    def __init__(self, model, **options):
        global LOADS
        LOADS += 1
        self.name = model

    def update_parameter(self, callback):
        self.callback = callback

    def separate_audio_file(self, path):
        print("noise on stdout")
        text = path.read_text()
        if text == "damaged":
            raise ValueError("cannot read " + str(path))
        if text == "exit":
            sys.exit("fatal")
        if text == "crash":
            print("last words", file=sys.stderr, flush=True)
            os._exit(9)
        if text == "noisy":
            sys.stderr.write("x" * 300000)
        if text == "binary":
            sys.stderr.buffer.write(b"\\xff" + b"x" * 300000)
        if text == "slow":
            time.sleep(60)
        for offset in (0, 50):
            for state in ("start", "end"):
                self.callback({"segment_offset": offset, "audio_length": 100, "state": state,
                               "model_idx_in_bag": 0, "models": 1})
        stem = "full disk" if text == "full disk" else f"{self.name} {LOADS} {os.getpid()}"
        return Audio("input"), {"vocals": Audio(stem)}

def save_audio(source, path, **options):
    if source == "full disk":
        raise OSError(source)
    Path(path).write_text(source)
'''
SEPARATE = '''
from argparse import Namespace

class Parser:
    def parse_args(self, args):
        return Namespace(device="cpu", shifts=1, overlap=0.25, split=True, segment=None, jobs=0,
                         clip_mode="rescale")

get_parser = Parser
'''


@pytest.fixture
def run(tmp_path, monkeypatch):
    package = tmp_path / "packages" / "demucs"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "api.py").write_text(API)
    (package / "separate.py").write_text(SEPARATE)
    monkeypatch.setenv("FREED", str(tmp_path / "freed"))
    monkeypatch.setenv("PYTHONPATH", str(package.parent))
    monkeypatch.setattr(settings, "DEMUCS_IDLE_SECONDS", 30)
    workers = DemucsWorkers()
    count = iter(range(100))

    def call(text="ok", model="m1", timeout=10, on_progress=None):
        """Return (model, number of loads, process ID)."""
        audio, output = tmp_path / "audio", tmp_path / f"out{next(count)}"
        audio.write_text(text)
        workers.separate(audio, model, output, timeout, on_progress)
        name, loads, pid = (output / "vocals.wav").read_text().split()
        return name, int(loads), int(pid)

    call.workers = workers
    yield call
    for worker in workers._idle:
        worker.stop()


def test_the_next_job_uses_the_loaded_model(run):
    first, second = run(), run()
    assert first == second == ("m1", 1, first[2])


def test_a_different_model_replaces_the_first_one(run):
    _, _, pid = run()
    assert run(model="m2") == ("m2", 2, pid)
    assert run() == ("m1", 3, pid)


def test_the_progress_is_reported(run):
    values = []
    run(on_progress=values.append)
    assert values == [0, 0.5]


@pytest.mark.parametrize("text", ["damaged", "exit"])
def test_the_process_continues_after_a_failed_job(run, text):
    _, _, pid = run()
    with pytest.raises(DemucsError):
        run(text)
    assert run()[2] == pid


def test_a_crash_gives_the_last_lines_and_the_next_job_runs(run):
    with pytest.raises(DemucsError, match="(?s)code 9.*last words"):
        run("crash")
    assert run()[0] == "m1"


@pytest.mark.parametrize("text", ["noisy", "binary"])
def test_much_error_text_does_not_block_the_process(run, text):
    assert run(text)


@pytest.mark.parametrize("text", ["ok", "full disk"])
def test_an_idle_process_does_not_keep_the_audio(run, tmp_path, text):
    if text == "ok":
        run()
    else:
        with pytest.raises(DemucsError):
            run(text)
    end = time.monotonic() + 5
    while len((tmp_path / "freed").read_text().splitlines() if (tmp_path / "freed").exists() else []) < 2:
        assert time.monotonic() < end, "the process keeps the input or a stem"
        time.sleep(0.02)


def test_the_end_of_the_process_is_not_logged_with_the_id_of_its_first_job(run, monkeypatch, caplog):
    monkeypatch.setattr(settings, "MEMORY_CHECK_INTERVAL", 0.05)
    add_request_id_to_logs()
    caplog.set_level("INFO")
    token = request_id.set("job-1")
    try:
        _, _, pid = run()
    finally:
        request_id.reset(token)
    run.workers._idle[0].stop()
    end = time.monotonic() + 5
    while not (lines := [r for r in caplog.records if "Peak memory" in r.message]):
        assert time.monotonic() < end, "no line in the log"
        time.sleep(0.02)
    assert (lines[0].request_id, f"(PID {pid})" in lines[0].message) == ("-", True)


def test_a_timeout_stops_the_process(run):
    _, _, pid = run()
    with pytest.raises(subprocess.TimeoutExpired):
        run("slow", timeout=0.3)
    assert not psutil.pid_exists(pid)
    assert run()[2] != pid


def _wait_until_gone(pid):
    end = time.monotonic() + 5
    while psutil.pid_exists(pid) and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE:
        assert time.monotonic() < end, "the process still runs"
        time.sleep(0.05)


def test_an_idle_process_stops_and_the_next_job_starts_a_new_one(run, monkeypatch):
    monkeypatch.setattr(settings, "DEMUCS_IDLE_SECONDS", 0)
    _, _, pid = run()
    assert run()[2] != pid  # also when the process is about to stop
    _wait_until_gone(pid)


def test_the_process_stops_when_the_api_is_gone(run):
    _, _, pid = run()
    run.workers._idle[0].process.stdin.close()
    _wait_until_gone(pid)


def test_progress_with_a_bag_of_models():
    info = {"segment_offset": 50, "audio_length": 100, "model_idx_in_bag": 1, "models": 4}
    assert progress_of(info) == 0.375
    assert progress_of({**info, "segment_offset": 500}) == 0.5


def test_a_process_that_stops_in_the_middle_of_an_event(run, tmp_path, monkeypatch):
    python = tmp_path / "python"
    python.write_text("#!/bin/sh\nread job\necho '{\"event\": \"started\"}'\nprintf '{\"event\": \"do'\nexit 3\n")
    python.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(python))
    with pytest.raises(DemucsError, match="code 3"):
        run()


def test_a_process_that_cannot_start_gives_the_reason(run, tmp_path, monkeypatch):
    python = tmp_path / "python"
    python.write_text("#!/bin/sh\necho no python >&2\nexit 3\n")
    python.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(python))
    with pytest.raises(DemucsError, match="(?s)code 3.*no python"):
        run()
