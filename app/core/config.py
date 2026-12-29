"""
Configuration settings for the Music Tools API Service
"""

from pathlib import Path
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


# The bit rates of MPEG-1 Layer III. ffmpeg uses a different one for any other value.
_MP3_BITRATES = (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)


class Settings(BaseSettings):
    """Application settings"""
    
    # API Configuration
    API_HOST: str = "0.0.0.0"
    API_PORT: int = 8000
    DEBUG: bool = False
    
    # File Storage
    BASE_DIR: Path = Path(__file__).parent.parent.parent
    UPLOAD_DIR: Path = BASE_DIR / "uploads"
    OUTPUT_DIR: Path = BASE_DIR / "outputs"
    TEMP_DIR: Path = BASE_DIR / "temp"
    
    # File Limits
    MAX_FILE_SIZE_MB: int = 100

    @property
    def MAX_FILE_SIZE_BYTES(self) -> int:
        """Upload size limit in bytes. Always follows MAX_FILE_SIZE_MB."""
        return self.MAX_FILE_SIZE_MB * 1024 * 1024
    
    # Memory Management
    MEMORY_LIMIT_MB: int = 2048  # 2GB memory limit for processing
    MEMORY_WARNING_THRESHOLD_MB: int = 1536  # Warning at 1.5GB
    # Stem separations at the same time. Each one loads torch and the model, and uses all CPU cores.
    MAX_CONCURRENT_OPERATIONS: int = 1  # In each API process
    OPERATION_WAIT_SECONDS: int = 30  # How long a request waits for a free slot before a 503
    MAX_QUEUED_JOBS: int = Field(default=10, ge=0)  # Jobs that wait in each API process
    STREAMING_CHUNK_SIZE: int = 1024 * 1024  # 1MB chunks for file copies
    PROCESS_MEMORY_LIMIT_MB: int = 4096  # 4GB limit for subprocess operations
    MEMORY_CHECK_INTERVAL: int = 10  # Check memory every 10 seconds during processing
    
    # File Upload Validation
    ALLOWED_AUDIO_EXTENSIONS: list = [".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wma"]
    ALLOWED_MIME_TYPES: list = [
        "audio/mpeg",       # MP3
        "audio/wav",        # WAV
        "audio/x-wav",      # WAV (alternative)
        "audio/flac",       # FLAC
        "audio/mp4",        # M4A/AAC
        "audio/aac",        # AAC
        "audio/ogg",        # OGG
        "audio/opus",       # OPUS
        "audio/x-ms-wma",   # WMA
        "application/octet-stream"  # Generic binary (needs content validation)
    ]
    
    # Cleanup Configuration
    CLEANUP_INTERVAL_HOURS: int = 24
    FILE_RETENTION_HOURS: int = 48
    # Largest size of OUTPUT_DIR. The results with the oldest last use go first. 0 means no limit.
    MAX_OUTPUT_SIZE_MB: int = Field(default=0, ge=0)
    # Return the stored result when a request is equal to an earlier one.
    ENABLE_RESULT_CACHE: bool = True
    
    # YouTube Download Settings
    DEFAULT_AUDIO_QUALITY: int = 0  # 0 = best, 10 = worst
    DEFAULT_AUDIO_FORMAT: str = "mp3"
    SUPPORTED_AUDIO_FORMATS: list = ["mp3", "m4a", "wav", "flac", "aac", "opus"]
    YOUTUBE_COOKIES_FILE: str = ""  # Optional: Path to cookies file for YouTube authentication
    # Optional: browser name for yt-dlp cookie import (for example "firefox").
    # Empty means no browser cookies. Use it only on a machine with that browser profile.
    YOUTUBE_COOKIES_FROM_BROWSER: str = ""
    # Limits for one YouTube download. 0 means no limit.
    MAX_VIDEO_DURATION_MINUTES: int = 180
    MAX_DOWNLOAD_SIZE_MB: int = 500
    
    # Demucs Settings
    DEFAULT_DEMUCS_MODEL: str = "htdemucs"
    # Default supported models. Can be overridden in production with DEMUCS_MODELS_ALLOWLIST.
    SUPPORTED_DEMUCS_MODELS: list = [
        "htdemucs",
        "htdemucs_ft", 
        "mdx_extra",
        "mdx_extra_q"
    ]
    # Optional comma-separated allowlist (server-only override).
    # Example: "htdemucs,mdx_extra_q" to disable heavier models.
    DEMUCS_MODELS_ALLOWLIST: str = ""
    # How long the Demucs process keeps the model in memory after a job.
    DEMUCS_IDLE_SECONDS: int = Field(default=300, ge=0)
    DEFAULT_STEM_FORMAT: str = "mp3"
    STEM_MP3_BITRATE_KBPS: int = 192  # One of the MP3 bit rates in _MP3_BITRATES
    SUPPORTED_STEM_FORMATS: list = ["wav", "mp3", "flac"]

    @property
    def supported_demucs_models_list(self) -> list:
        """Return supported Demucs models, optionally overridden by env allowlist.

        An allowlist with only unknown names permits no model.
        """
        if not self.DEMUCS_MODELS_ALLOWLIST:
            return self.SUPPORTED_DEMUCS_MODELS

        models = [m.strip() for m in self.DEMUCS_MODELS_ALLOWLIST.split(",") if m.strip()]
        # Keep only models that exist in the default list (prevents typos enabling arbitrary strings).
        return [m for m in models if m in self.SUPPORTED_DEMUCS_MODELS]
    
    # Request Timeout Settings (in seconds)
    API_REQUEST_TIMEOUT: int = 120  # 2 minutes for regular API requests
    YOUTUBE_DOWNLOAD_TIMEOUT: int = 600  # 10 minutes for one YouTube download, in total
    YOUTUBE_SOCKET_TIMEOUT: int = 30  # Longest wait for one network operation of yt-dlp
    STEM_SEPARATION_TIMEOUT: int = 1800  # 30 minutes for stem separation
    
    # Background Tasks
    REDIS_URL: str = "redis://localhost:6379/0"

    # Security
    API_KEY_HEADER: str = "X-API-Key"
    REQUIRE_API_KEY: bool = False
    VALID_API_KEYS: str = ""
    ALLOWED_ORIGINS: str = "http://localhost:3000,http://localhost:8080"
    
    # Proxies that may set X-Forwarded-For. Comma-separated IP addresses or networks.
    # Only a request from one of these addresses can choose the client address.
    # Behind Docker Compose, list only the address of the Nginx container. In a wider
    # range, each client could choose its own rate limit key.
    TRUSTED_PROXIES: str = "127.0.0.1,::1"

    # Rate Limiting
    ENABLE_RATE_LIMITING: bool = True
    RATE_LIMIT_STORAGE_URI: str = ""
    # Rate limits per minute for different operation types
    RATE_LIMIT_HEAVY_OPERATIONS: str = "3/minute"  # Stem separation, YouTube downloads
    RATE_LIMIT_LIGHT_OPERATIONS: str = "20/minute"  # Downloads, models list
    RATE_LIMIT_INFO_OPERATIONS: str = "60/minute"  # Health checks, info endpoints

    @field_validator("STEM_MP3_BITRATE_KBPS")
    @classmethod
    def _known_mp3_bitrate(cls, value: int) -> int:
        if value not in _MP3_BITRATES:
            raise ValueError(f"Use one of {', '.join(map(str, _MP3_BITRATES))}")
        return value

    @model_validator(mode="after")
    def _derive_redis_urls(self):
        """Default the rate limit storage URI to REDIS_URL after the environment loads."""
        if not self.RATE_LIMIT_STORAGE_URI:
            self.RATE_LIMIT_STORAGE_URI = self.REDIS_URL
        return self

    @property
    def valid_api_keys_list(self) -> list:
        """Parse comma-separated API keys into a list"""
        if not self.VALID_API_KEYS:
            return []
        return [key.strip() for key in self.VALID_API_KEYS.split(',') if key.strip()]
    
    @property
    def allowed_origins_list(self) -> list:
        """Parse comma-separated origins into a list"""
        if not self.ALLOWED_ORIGINS:
            return []
        return [origin.strip() for origin in self.ALLOWED_ORIGINS.split(',') if origin.strip()]

    # Logging
    LOG_LEVEL: str = "INFO"

    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=True,
        extra="ignore",  # Allow extra fields to be ignored
    )


# Global settings instance
settings = Settings()


def get_settings() -> Settings:
    """Get application settings"""
    return settings
