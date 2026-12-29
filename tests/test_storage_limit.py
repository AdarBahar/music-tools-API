import fcntl
import os
import threading
import time
import uuid
from contextlib import contextmanager

import pytest

from app.core import cleanup
from app.core.cleanup import enforce_storage_limit
from app.core.config import settings

MB = 1024 * 1024


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(settings, "MAX_OUTPUT_SIZE_MB", 3)

    def add(age_minutes, name=None, read_minutes=None, stems=0):
        path = tmp_path / (name or (str(uuid.uuid4()) + ("" if stems else " - song.mp3")))
        files = [path]
        if stems:
            path.mkdir()
            files = [path / f"{i}.mp3" for i in range(stems)]
        written = time.time() - age_minutes * 60
        read = written if read_minutes is None else time.time() - read_minutes * 60
        for file in files:
            file.write_bytes(b"x" * MB)
            os.utime(file, (read, written))
        if stems:
            os.utime(path, (written, written))
        return path

    return add


def test_the_oldest_results_go_first(store):
    paths = [store(age) for age in (60, 300, 120, 240, 180)]
    assert enforce_storage_limit() == 2
    assert [p.exists() for p in paths] == [True, False, True, False, True]


def test_a_result_that_somebody_reads_stays(store):
    read = store(300, read_minutes=30)
    others = [store(age) for age in (100, 110, 120)]
    assert enforce_storage_limit() == 1
    assert read.exists() and [p.exists() for p in others] == [True, True, False]


def test_all_stems_of_a_job_go_together(store):
    job = store(300, stems=4)
    song = store(200)
    assert enforce_storage_limit() == 1
    assert not job.exists() and song.exists()


def test_new_results_and_other_files_stay(store, caplog):
    paths = [store(5), store(5, stems=4), store(500, name="notes.txt")]
    caplog.set_level("WARNING", logger=cleanup.logger.name)
    assert enforce_storage_limit() == 0
    assert all(p.exists() for p in paths)
    assert "too new to remove" in caplog.text


def test_zero_means_no_limit(store, monkeypatch):
    monkeypatch.setattr(settings, "MAX_OUTPUT_SIZE_MB", 0)
    path = [store(500) for _ in range(5)][0]
    assert enforce_storage_limit() == 0 and path.exists()


def test_a_link_is_removed_and_its_target_stays(store, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside") / "keep.bin"
    outside.write_bytes(b"x")
    link = settings.OUTPUT_DIR / f"{uuid.uuid4()} - link.mp3"
    link.symlink_to(outside.parent)
    old = time.time() - 9999
    os.utime(link, (old, old), follow_symlinks=False)
    for _ in range(4):
        store(5)
    enforce_storage_limit()
    assert outside.exists() and not link.is_symlink()


@contextmanager
def lock_of_another_process():
    directory = os.open(settings.OUTPUT_DIR, os.O_RDONLY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        yield
    finally:
        os.close(directory)  # also releases the lock


def test_only_one_process_removes_results(store):
    """Two processes that remove the same results at one time would both remove too much."""
    paths = [store(100 + i) for i in range(5)]
    thread = threading.Thread(target=enforce_storage_limit, daemon=True)
    with lock_of_another_process():
        thread.start()
        thread.join(0.3)
        assert thread.is_alive() and all(p.exists() for p in paths)
    thread.join(5)
    assert sum(p.exists() for p in paths) == 3


def test_the_removal_of_expired_files_uses_the_same_lock(store):
    """A size check in a different process would count the files that this one removes."""
    expired = store(60 * (settings.FILE_RETENTION_HOURS + 1))
    thread = threading.Thread(target=cleanup.cleanup_all_directories, daemon=True)
    with lock_of_another_process():
        thread.start()
        thread.join(0.3)
        assert thread.is_alive() and expired.exists()
    thread.join(5)
    assert not expired.exists()


def test_an_error_does_not_fail_the_job(monkeypatch):
    def broken():
        raise OSError("disk")

    monkeypatch.setattr(cleanup, "enforce_storage_limit", broken)
    cleanup.store_completed()


def test_a_new_result_starts_the_check(client, auth, store, monkeypatch):
    from app.services import stem_service
    from test_stems import WAV, FakeDemucs
    FakeDemucs.fail = False
    monkeypatch.setattr(stem_service, "demucs_workers", FakeDemucs())
    old = [store(500) for _ in range(4)]
    r = client.post("/api/v1/separate-stems", headers=auth, files={"file": ("a.wav", WAV, "audio/wav")},
                    data={"output_format": "wav"})
    assert r.status_code == 200, r.text
    assert sum(p.exists() for p in old) == 2  # 2 MB and the small stems fit in 3 MB
    assert client.get(r.json()["stems"]["vocals"], headers=auth).status_code == 200
