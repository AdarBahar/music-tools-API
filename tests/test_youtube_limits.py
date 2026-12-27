"""Download limits and error text. A local extractor replaces the YouTube one."""

import http.server
import io
import shutil
import threading
import wave

import pytest
import yt_dlp
from yt_dlp.extractor.common import InfoExtractor
from yt_dlp.utils import ExtractorError

from app.core.config import settings
from app.services import stem_service, youtube_service

URL = "https://www.youtube.com/watch?v=abc"


class FakeIE(InfoExtractor):
    _VALID_URL = r"https://www\.youtube\.com/.*"
    info = {}
    error = None
    calls = 0

    def _real_extract(self, url):
        FakeIE.calls += 1
        if self.error:
            raise self.error
        return {"id": "abc", "title": "t", "ext": "mp3",
                "url": "http://127.0.0.1:9/a.mp3", **self.info}


@pytest.fixture
def fake_youtube(monkeypatch):
    class OfflineYDL(yt_dlp.YoutubeDL):
        def __init__(self, params=None):
            super().__init__({**(params or {}), "retries": 0}, auto_init=False)
            self.add_info_extractor(FakeIE())

    monkeypatch.setattr(yt_dlp, "YoutubeDL", OfflineYDL)
    monkeypatch.setattr(FakeIE, "info", {})
    monkeypatch.setattr(FakeIE, "error", None)
    monkeypatch.setattr(FakeIE, "calls", 0)
    return FakeIE


def _convert(client, auth, **body):
    return client.post("/api/v1/youtube-to-mp3", json={"url": URL, **body}, headers=auth)


@pytest.mark.parametrize("metadata", [True, False])
@pytest.mark.parametrize("info,text", [
    ({"duration": 181 * 60}, "too long"),
    ({"is_live": True}, "Live streams"),
])
def test_video_over_a_limit_gives_422(client, auth, fake_youtube, info, text, metadata):
    fake_youtube.info = info
    r = _convert(client, auth, extract_metadata=metadata)
    assert r.status_code == 422, r.text
    assert text in r.json()["error"]


def test_upcoming_stream_gives_502_with_the_reason(client, auth, fake_youtube):
    """yt-dlp raises before the limit check, because the stream has no formats."""
    fake_youtube.error = ExtractorError("This live event will begin in 2 hours.", expected=True)
    r = _convert(client, auth)
    assert r.status_code == 502
    assert r.json()["error"] == "Download failed: This live event will begin in 2 hours."


def test_size_limit_counts_announced_and_received_bytes(monkeypatch):
    monkeypatch.setattr(settings, "MAX_DOWNLOAD_SIZE_MB", 1)
    youtube_service.check_download_size({"total_bytes": 1024 * 1024})
    for key in ("total_bytes", "downloaded_bytes"):
        with pytest.raises(youtube_service.DownloadLimitError):
            youtube_service.check_download_size({key: 1024 * 1024 + 1})
    monkeypatch.setattr(settings, "MAX_DOWNLOAD_SIZE_MB", 0)
    youtube_service.check_download_size({"total_bytes": 10 ** 12})


def test_expected_error_reaches_the_client(client, auth, fake_youtube):
    fake_youtube.error = ExtractorError("Private video", expected=True)
    r = _convert(client, auth)
    assert r.status_code == 502
    assert r.json()["error"] == "Download failed: Private video"


@pytest.mark.parametrize("error", [
    ExtractorError("bad /srv/secret/x"),
    ExtractorError("bad", expected=True, cause=OSError("/srv/secret/x")),
    OSError("/srv/secret/x"),
])
def test_other_errors_hide_server_paths(client, auth, fake_youtube, error):
    fake_youtube.error = error
    r = _convert(client, auth)
    assert r.status_code == 502
    assert "secret" not in r.text


def test_stem_error_hides_server_paths(client, auth, monkeypatch):
    def broken(self, *args):
        raise FileNotFoundError("/srv/secret/model.th")

    monkeypatch.setattr(stem_service.StemSeparationService, "_validate_model_name", broken)
    r = client.post("/api/v1/separate-stems", headers=auth,
                    files={"file": ("a.wav", b"RIFF\x24\x00\x00\x00WAVE" + b"\x00" * 64, "audio/wav")})
    assert r.status_code == 500
    assert "secret" not in r.text


def test_info_hides_signed_urls_and_headers(client, auth, fake_youtube):
    fake_youtube.info = {"formats": [{
        "format_id": "140", "ext": "m4a", "acodec": "mp4a", "vcodec": "none",
        "url": "http://127.0.0.1:9/signed", "http_headers": {"Cookie": "private"},
    }]}
    r = client.get("/api/v1/youtube-info", params={"url": URL}, headers=auth)
    assert r.status_code == 200, r.text
    assert "signed" not in r.text and "private" not in r.text
    assert r.json()["info"]["audio_formats"][0]["format_id"] == "140"


def test_info_has_a_rate_limit(client, auth):
    codes = [client.get("/api/v1/youtube-info", params={"url": "https://evil.example/"},
                        headers=auth).status_code for _ in range(21)]
    assert codes == [400] * 20 + [429]


@pytest.fixture
def media_url():
    """A local server with a short silent WAV file."""
    data = io.BytesIO()
    with wave.open(data, "wb") as w:
        w.setparams((1, 2, 8000, 0, "NONE", ""))
        w.writeframes(b"\x00" * 16000)

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(data.getvalue())))
            self.end_headers()
            self.wfile.write(data.getvalue())

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/a.wav"
    server.shutdown()
    server.server_close()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_download_works_with_one_extraction(client, auth, fake_youtube, media_url):
    fake_youtube.info = {"url": media_url, "ext": "wav", "title": "My Song", "duration": 1}
    r = _convert(client, auth, audio_format="flac")
    assert r.status_code == 200, r.text
    assert r.json()["filename"] == "My Song.flac"
    assert r.json()["metadata"]["title"] == "My Song"
    assert fake_youtube.calls == 1
    assert client.get(r.json()["download_url"], headers=auth).content[:4] == b"fLaC"


def test_download_over_the_size_limit_gives_422(client, auth, fake_youtube, media_url, monkeypatch):
    monkeypatch.setattr(youtube_service, "check_download_size", _tiny_limit)
    fake_youtube.info = {"url": media_url, "ext": "wav"}
    r = _convert(client, auth)
    assert r.status_code == 422, r.text
    assert "too large" in r.json()["error"]


def _tiny_limit(status):
    raise youtube_service.DownloadLimitError("The download is too large.")
