"""
Pydantic models for API requests
"""

from pydantic import BaseModel, HttpUrl, Field, field_validator

from app.core.config import settings


class YouTubeToMP3Request(BaseModel):
    """Request model for YouTube to MP3 conversion"""
    
    url: HttpUrl = Field(
        ...,
        description="Link to one YouTube video: youtube.com, youtu.be or music.youtube.com. Not a playlist or a channel.",
        json_schema_extra={"example": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"}
    )
    audio_quality: int = Field(
        default=settings.DEFAULT_AUDIO_QUALITY,
        ge=0, le=10,
        description="A number from 0 (best quality, largest file) to 10 (lowest quality, smallest file). "
                    "It has an effect for mp3, m4a and aac. It has no effect for wav, flac and opus.",
        json_schema_extra={"example": 0}
    )
    audio_format: str = Field(
        default=settings.DEFAULT_AUDIO_FORMAT,
        description="Format of the audio file. wav and flac are lossless and give large files.",
        # Only for the schema. The validator below makes the check.
        json_schema_extra={"example": "mp3", "enum": settings.SUPPORTED_AUDIO_FORMATS}
    )
    extract_metadata: bool = Field(
        default=True,
        description="true: the response has the title, duration, thumbnail and other data of the video. false: metadata is null.",
        json_schema_extra={"example": True}
    )
    
    @field_validator('audio_format')
    @classmethod
    def validate_audio_format(cls, v):
        if v not in settings.SUPPORTED_AUDIO_FORMATS:
            raise ValueError(f"Unsupported audio format. Supported: {settings.SUPPORTED_AUDIO_FORMATS}")
        return v
    
    @field_validator('url')
    @classmethod
    def validate_youtube_url(cls, v):
        from urllib.parse import urlparse
        youtube_domains = {
            'youtube.com', 'www.youtube.com', 'm.youtube.com',
            'youtu.be', 'www.youtu.be', 'music.youtube.com'
        }
        if urlparse(str(v)).hostname not in youtube_domains:
            raise ValueError("URL must be a valid YouTube URL")
        return v
