"""The upload copy and the stem conversions run in worker threads."""

import asyncio
import io
import threading

import pytest

from app.core.config import settings
from app.core.memory_management import streaming_handler
from app.services.stem_service import StemProcessingError, StemSeparationService

STEMS = ("vocals", "drums", "bass", "other")


@pytest.fixture
def stems_dir(tmp_path):
    for name in STEMS:
        (tmp_path / f"{name}.wav").write_bytes(name.encode())
    return tmp_path


def _process(stems_dir, job, stems=None, fmt="mp3"):
    return asyncio.run(StemSeparationService()._process_stems(str(stems_dir), job, fmt, stems))


def test_stems_are_converted_at_the_same_time(stems_dir, monkeypatch):
    barrier = threading.Barrier(4)  # breaks if the four conversions do not overlap

    async def convert(self, source, target, fmt):
        await asyncio.to_thread(barrier.wait, 5)
        return True

    monkeypatch.setattr(StemSeparationService, "_convert_audio_format_async", convert)
    assert set(_process(stems_dir, "together")) == set(STEMS)


def test_the_job_directory_is_removed_after_the_last_conversion(stems_dir, out_dir, monkeypatch):
    finished = []

    async def convert(self, source, target, fmt):
        if "vocals" in source:
            return False
        await asyncio.sleep(0.2)
        with open(target, "wb") as f:  # fails if the directory is already gone
            f.write(b"x")
        finished.append(source)
        return True

    monkeypatch.setattr(StemSeparationService, "_convert_audio_format_async", convert)
    with pytest.raises(StemProcessingError):
        _process(stems_dir, "late")
    assert len(finished) == 3
    assert not (out_dir / "late").exists()


def test_a_repeated_stem_is_converted_one_time(stems_dir, monkeypatch):
    calls = []

    async def convert(self, source, target, fmt):
        calls.append(source)
        return True

    monkeypatch.setattr(StemSeparationService, "_convert_audio_format_async", convert)
    _process(stems_dir, "repeat", ["vocals", "vocals"])
    assert len(calls) == 1


class Upload:
    filename = "a.wav"

    def __init__(self, data):
        self.threads = set()
        outer = self

        class File(io.BytesIO):
            def read(self, size=-1):
                outer.threads.add(threading.get_ident())
                return super().read(size)

        self.file = File(data)


def test_upload_is_copied_in_one_worker_thread():
    data = bytes(range(256)) * 10000  # more than two chunks
    upload = Upload(data)
    path = asyncio.run(streaming_handler.stream_upload_to_temp(upload))
    assert path.read_bytes() == data
    path.unlink()
    assert len(upload.threads) == 1 and threading.get_ident() not in upload.threads


def test_upload_over_the_limit_leaves_no_file(monkeypatch):
    monkeypatch.setattr(settings, "MAX_FILE_SIZE_MB", 1)
    before = set(settings.TEMP_DIR.iterdir())
    with pytest.raises(ValueError):
        asyncio.run(streaming_handler.stream_upload_to_temp(Upload(b"x" * (1024 * 1024 + 1))))
    assert set(settings.TEMP_DIR.iterdir()) == before
