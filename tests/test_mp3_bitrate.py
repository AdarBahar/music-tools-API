import asyncio
import shutil
import subprocess

import pytest
from pydantic import ValidationError

from app.core.config import Settings, settings
from app.services.stem_service import StemSeparationService


def test_only_mp3_bit_rates_are_permitted(monkeypatch):
    monkeypatch.setenv("STEM_MP3_BITRATE_KBPS", "320")
    assert Settings().STEM_MP3_BITRATE_KBPS == 320
    monkeypatch.setenv("STEM_MP3_BITRATE_KBPS", "200")
    with pytest.raises(ValidationError):
        Settings()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
@pytest.mark.parametrize("kbps", [128, 320])
def test_the_stem_has_the_configured_bit_rate(tmp_path, monkeypatch, kbps):
    monkeypatch.setattr(settings, "STEM_MP3_BITRATE_KBPS", kbps)
    source, target = tmp_path / "a.wav", tmp_path / "a.mp3"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=d=2:r=44100", str(source)], check=True)
    assert asyncio.run(StemSeparationService()._convert_audio_format_async(str(source), str(target), "mp3"))
    rate = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=bit_rate", "-of", "csv=p=0",
                           str(target)], capture_output=True, text=True, check=True).stdout
    assert int(rate) == kbps * 1000
