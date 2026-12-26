"""Operation metrics and per-upload resources."""

import atexit

from prometheus_client import REGISTRY

from app.core.metrics import MetricsContext
from app.services import stem_service, youtube_service


def _active(operation):
    return REGISTRY.get_sample_value("api_active_operations", {"operation_type": operation})


def _errors(operation):
    return REGISTRY.get_sample_value(
        "api_errors_total", {"endpoint": operation, "error_type": "operation_failed"}) or 0


def test_gauge_counts_operations_that_overlap(client):
    first, second = MetricsContext("overlap"), MetricsContext("overlap")
    first.__enter__()
    second.__enter__()
    assert _active("overlap") == 2
    first.__exit__(None, None, None)
    assert _active("overlap") == 1
    second.__exit__(None, None, None)
    assert _active("overlap") == 0


def test_failed_download_counts_as_an_error(client, auth, monkeypatch):
    monkeypatch.setattr(youtube_service.YouTubeService, "download_audio",
                        lambda self, **k: {"success": False, "error": "x"})
    before = _errors("youtube_download")
    client.post("/api/v1/youtube-to-mp3", json={"url": "https://youtu.be/abc"}, headers=auth)
    assert _errors("youtube_download") == before + 1


def test_failed_separation_is_counted_and_leaves_no_exit_callback(client, auth, monkeypatch):
    async def failed(self, **kwargs):
        return {"success": False, "error": "x"}

    monkeypatch.setattr(stem_service.StemSeparationService, "separate_stems", failed)
    before, callbacks = _errors("stem_separation"), atexit._ncallbacks()
    r = client.post("/api/v1/separate-stems", headers=auth,
                    files={"file": ("a.wav", b"RIFF\x24\x00\x00\x00WAVE" + b"\x00" * 64, "audio/wav")})
    assert r.status_code == 500
    assert _errors("stem_separation") == before + 1
    assert atexit._ncallbacks() == callbacks
