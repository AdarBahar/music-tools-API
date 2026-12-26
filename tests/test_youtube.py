import pytest

from app.api.routes.youtube import canonical_video_url, validate_youtube_url
from app.services import youtube_service

GOOD = [
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    "https://music.youtube.com/watch?v=dQw4w9WgXcQ",
    "https://www.youtube.com/watch?v=abc&feature=share",
    "https://www.youtube.com/watch?v=abc&ab_channel=X",
    "https://youtu.be/dQw4w9WgXcQ?si=abc",
    "https://www.youtube.com/shorts/abc123",
    "https://www.youtube.com/live/abc123",
    "https://www.youtube.com/watch?v=abc&list=PL123&index=2",
]
BAD = [
    "https://evil.example/?x=youtube.com",
    "https://youtube.com.evil.example/watch?v=1",
    "ftp://www.youtube.com/watch?v=1",
    "https://www.youtube.com/watch?v=1&redirect=http://x",
    "https://youtube.com@evil.example/watch?v=1",
    "javascript:alert(1)",
    # Pages with more than one video
    "https://www.youtube.com/playlist?list=PL123",
    "https://www.youtube.com/channel/UC123/videos",
    "https://www.youtube.com/@name",
    "https://www.youtube.com/c/name",
    "https://www.youtube.com/watch?list=PL123",
    "https://www.youtube.com/watch?v=",
    "https://www.youtube.com/",
    "https://www.youtube.com/results",
    "https://youtu.be/",
    "https://www.youtube.com/embed/videoseries?list=PL123",
    "https://www.youtube.com/watch?v=a&v=b",
]


@pytest.mark.parametrize("url", GOOD)
def test_valid_links_pass(url):
    assert validate_youtube_url(url)


@pytest.mark.parametrize("url", BAD)
def test_hostile_links_fail(url):
    assert not validate_youtube_url(url)


def test_bad_url_gives_400(client, auth):
    r = client.post("/api/v1/youtube-to-mp3", json={"url": "https://www.youtube.com/watch?v=a&zz=1"}, headers=auth)
    assert r.status_code == 400


def test_fake_host_in_query_is_rejected_by_model(client, auth):
    r = client.post("/api/v1/youtube-to-mp3", json={"url": "https://evil.example/?x=youtube.com"}, headers=auth)
    assert r.status_code == 422


def test_failed_download_gives_502(client, auth, monkeypatch):
    monkeypatch.setattr(youtube_service.YouTubeService, "download_audio",
                        lambda self, **k: {"success": False, "error": "boom"})
    r = client.post("/api/v1/youtube-to-mp3", json={"url": "https://music.youtube.com/watch?v=abc"}, headers=auth)
    assert r.status_code == 502
    assert r.json()["success"] is False and r.json()["error"] == "boom"


def test_cookie_options(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "YOUTUBE_COOKIES_FILE", "")
    monkeypatch.setattr(settings, "YOUTUBE_COOKIES_FROM_BROWSER", "")
    assert youtube_service.build_cookie_opts() == {}
    monkeypatch.setattr(settings, "YOUTUBE_COOKIES_FROM_BROWSER", "firefox")
    assert youtube_service.build_cookie_opts() == {"cookiesfrombrowser": ("firefox", None)}


def test_long_cjk_title_fits_the_255_byte_file_name_limit():
    import uuid
    from app.models.responses import VideoMetadata
    name = youtube_service.YouTubeService()._generate_filename(
        VideoMetadata(title="歌" * 80), str(uuid.uuid4()), "mp3")
    assert len(name.encode("utf-8")) <= 255
    assert name.endswith(".mp3")
    name.encode("utf-8").decode("utf-8")  # no cut character


@pytest.mark.parametrize("path", [
    "watch?v=abc&list=PL123", "embed/abc?list=PL123", "shorts/abc?list=PL123", "live/abc", "v/abc/",
])
def test_yt_dlp_gets_a_url_without_client_parameters(client, auth, monkeypatch, path):
    url = f"https://m.youtube.com/{path}"
    assert canonical_video_url(url) == "https://www.youtube.com/watch?v=abc"
    seen = []
    monkeypatch.setattr(youtube_service.YouTubeService, "download_audio",
                        lambda self, **k: seen.append(k["url"]) or {"success": False, "error": "x"})
    client.post("/api/v1/youtube-to-mp3", json={"url": url}, headers=auth)
    assert seen == ["https://www.youtube.com/watch?v=abc"]


def test_playlist_result_is_refused():
    for info in ({"_type": "playlist"}, {"entries": []}):
        with pytest.raises(youtube_service.DownloadLimitError):
            youtube_service.check_video_limits(info)
