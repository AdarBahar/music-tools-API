import pytest
from pydantic import ValidationError

from app.models.requests import YouTubeToMP3Request


def test_youtube_request_accepts_known_hosts():
    for url in ("https://www.youtube.com/watch?v=abc", "https://youtu.be/abc",
                "https://music.youtube.com/watch?v=abc"):
        assert YouTubeToMP3Request(url=url).audio_format


@pytest.mark.parametrize("url", ["https://evil.example/watch?v=abc",
                                 "https://youtube.com.evil.example/watch?v=abc"])
def test_youtube_request_rejects_other_hosts(url):
    with pytest.raises(ValidationError):
        YouTubeToMP3Request(url=url)


def test_youtube_request_rejects_unknown_audio_format():
    with pytest.raises(ValidationError):
        YouTubeToMP3Request(url="https://youtu.be/abc", audio_format="exe")


@pytest.mark.parametrize("field,value", [("stems", "guitar"),
                                         ("model", "no_such_model"),
                                         ("output_format", "exe")])
def test_stem_route_rejects_bad_values(client, auth, field, value):
    r = client.post("/api/v1/separate-stems", headers=auth, data={field: value},
                    files={"file": ("a.wav", b"RIFF\x24\x00\x00\x00WAVE" + b"\x00" * 64, "audio/wav")})
    assert r.status_code == 400
