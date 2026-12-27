"""Download limits and error text. A local extractor replaces the YouTube one."""

import http.server
import io
import shutil
import threading
import time
import wave
from pathlib import Path

import pytest
import yt_dlp
from yt_dlp.extractor.common import InfoExtractor
from yt_dlp.utils import ExtractorError

from app.api.routes import youtube as youtube_routes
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
            super().__init__(params, auto_init=False)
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


def _silent_wav():
    data = io.BytesIO()
    with wave.open(data, "wb") as w:
        w.setparams((1, 2, 8000, 0, "NONE", ""))
        w.writeframes(b"\x00" * 16000)
    return data.getvalue()


@pytest.fixture
def media_url():
    """A local server with a short silent WAV file."""
    data = _silent_wav()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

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


@pytest.fixture
def slow_media_url():
    """A local server that sends a small file for about 4 seconds."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(80 * 1024))
            self.end_headers()
            try:
                for _ in range(80):
                    self.wfile.write(b"\x00" * 1024)
                    time.sleep(0.05)
            except OSError:
                pass  # the client stopped

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/a.mp3"
    server.shutdown()
    server.server_close()


def test_slow_download_stops_at_the_time_limit(client, auth, fake_youtube, slow_media_url,
                                               out_dir, monkeypatch):
    monkeypatch.setattr(settings, "YOUTUBE_DOWNLOAD_TIMEOUT", 1)
    fake_youtube.info = {"url": slow_media_url}
    before = set(out_dir.iterdir())
    start = time.monotonic()
    r = _convert(client, auth)
    assert time.monotonic() - start < 3
    assert r.status_code == 504
    # The text comes from the service, not from the timeout middleware.
    assert r.json()["success"] is False
    assert r.json()["error"] == "The download took more than 1 seconds"
    assert set(out_dir.iterdir()) == before
    assert not list(settings.TEMP_DIR.iterdir())


def test_file_that_is_ready_too_late_is_not_stored(client, auth, fake_youtube, out_dir, monkeypatch):
    class Clock:
        now = 1000.0
        monotonic = staticmethod(lambda: Clock.now)

    def late(self, info, download=True, extra_info=None):
        file_id = Path(self.params["outtmpl"]["default"]).name.split(".")[0]
        (next(settings.TEMP_DIR.iterdir()) / f"{file_id}.mp3").write_bytes(b"x")
        Clock.now += settings.YOUTUBE_DOWNLOAD_TIMEOUT + 1

    monkeypatch.setattr(youtube_service, "time", Clock)
    monkeypatch.setattr(youtube_routes, "time", Clock)
    monkeypatch.setattr(yt_dlp.YoutubeDL, "process_ie_result", late)
    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info",
                        lambda self, url, download=True: {"title": "t"})
    before = set(out_dir.iterdir())
    assert _convert(client, auth).status_code == 504
    assert set(out_dir.iterdir()) == before


def test_time_limit_includes_the_wait_for_a_thread(fake_youtube, media_url):
    fake_youtube.info = {"url": media_url, "ext": "wav"}
    result = youtube_service.YouTubeService().download_audio(
        URL, started_at=time.monotonic() - settings.YOUTUBE_DOWNLOAD_TIMEOUT - 1)
    assert result["status_code"] == 504
    assert fake_youtube.calls == 0  # a late job does not contact YouTube


def test_route_starts_the_clock(client, auth, monkeypatch):
    class Clock:
        monotonic = staticmethod(lambda: 1234.5)

    seen = []
    monkeypatch.setattr(youtube_routes, "time", Clock)
    monkeypatch.setattr(youtube_service.YouTubeService, "download_audio",
                        lambda self, **k: seen.append(k["started_at"]) or {"success": False, "error": "x"})
    _convert(client, auth)
    assert seen == [1234.5]


def test_error_after_the_time_limit_gives_504(client, auth, fake_youtube, monkeypatch):
    class Clock:
        now = 1000.0
        monotonic = staticmethod(lambda: Clock.now)

    def late_error(self, url):
        Clock.now += settings.YOUTUBE_DOWNLOAD_TIMEOUT + 1
        raise ExtractorError("timed out", expected=True)

    monkeypatch.setattr(youtube_service, "time", Clock)
    monkeypatch.setattr(youtube_routes, "time", Clock)
    monkeypatch.setattr(fake_youtube, "_real_extract", late_error)
    assert _convert(client, auth).status_code == 504


@pytest.fixture
def stalled_hls_url():
    """A local HLS source. The first segment is complete, the others send nothing."""
    stop = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/a.m3u8":
                body = "#EXTM3U\n#EXT-X-TARGETDURATION:1\n" + "".join(
                    f"#EXTINF:1,\n{n}.ts\n" for n in range(4)) + "#EXT-X-ENDLIST\n"
                body = body.encode()
            elif self.path == "/0.ts":
                body = b"\x00" * 1024
            else:
                stop.wait(30)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/a.m3u8"
    stop.set()
    server.shutdown()
    server.server_close()


def test_stalled_fragments_stop_at_the_time_limit(client, auth, fake_youtube, stalled_hls_url,
                                                  out_dir, monkeypatch):
    monkeypatch.setattr(settings, "YOUTUBE_DOWNLOAD_TIMEOUT", 1)
    monkeypatch.setattr(settings, "YOUTUBE_SOCKET_TIMEOUT", 1)
    fake_youtube.info = {"url": stalled_hls_url, "protocol": "m3u8_native"}
    before = set(out_dir.iterdir())
    start = time.monotonic()
    r = _convert(client, auth)
    assert time.monotonic() - start < 3  # about 4 seconds without the check before a retry
    assert r.status_code == 504
    assert set(out_dir.iterdir()) == before


def test_missing_fragment_fails_the_download(client, auth, fake_youtube, stalled_hls_url,
                                             out_dir, monkeypatch):
    """yt-dlp must not skip the fragment and return a file with a gap."""
    monkeypatch.setattr(settings, "YOUTUBE_SOCKET_TIMEOUT", 0.1)
    # No conversion, so that the test also runs without ffmpeg.
    monkeypatch.setattr(yt_dlp.postprocessor.FFmpegExtractAudioPP, "run", lambda self, info: ([], info))
    fake_youtube.info = {"url": stalled_hls_url, "protocol": "m3u8_native"}
    before = set(out_dir.iterdir())
    r = _convert(client, auth)
    assert r.status_code == 502
    assert set(out_dir.iterdir()) == before
