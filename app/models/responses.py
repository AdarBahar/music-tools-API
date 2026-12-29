"""
Pydantic models for API responses
"""

from typing import Any, Dict, List, Literal, Optional
from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field


class VideoMetadata(BaseModel):
    """Video metadata model"""
    title: Optional[str] = None
    duration: Optional[int] = Field(None, description="Seconds")
    thumbnail_url: Optional[str] = None
    uploader: Optional[str] = None
    upload_date: Optional[str] = Field(None, description="YYYYMMDD")
    view_count: Optional[int] = None
    description: Optional[str] = None


class YouTubeToMP3Response(BaseModel):
    """Response model for YouTube to MP3 conversion"""
    success: bool
    message: Optional[str] = None
    file_id: Optional[str] = Field(None, description="ID for the download routes")
    filename: Optional[str] = None
    file_size_mb: Optional[float] = None
    metadata: Optional[VideoMetadata] = Field(None, description="null when extract_metadata is false")
    download_url: Optional[str] = Field(None, description="Path of the audio file on this server")
    cached: bool = Field(False, description="True for the stored result of an equal, earlier request")
    error: Optional[str] = Field(None, description="The reason, when success is false")


class StemFiles(BaseModel):
    """Download paths of the stems. A stem that was not requested is null."""
    vocals: Optional[str] = None
    drums: Optional[str] = None
    bass: Optional[str] = None
    other: Optional[str] = None


class StemSeparationResponse(BaseModel):
    """Response model for stem separation"""
    success: bool
    message: Optional[str] = None
    job_id: Optional[str] = Field(None, description="ID of the stem files, not of a job in the queue")
    stems: Optional[StemFiles] = None
    processing_time_seconds: Optional[float] = None
    cached: bool = Field(False, description="True for the stored result of an equal, earlier request")
    error: Optional[str] = Field(None, description="The reason, when success is false")


class JobResponse(BaseModel):
    """State of a job in the queue"""
    job_id: str
    status: Literal["queued", "running", "completed", "failed"]
    progress: float = Field(description="From 0 to 1")
    created_at: datetime = Field(description="UTC")
    status_url: str = Field(description="Path that returns the state of this job")
    result: Optional[StemSeparationResponse] = Field(None, description="Set when the status is completed")
    error: Optional[str] = Field(None, description="The reason, when the status is failed")
    status_code: Optional[int] = Field(
        None, description="When the status is failed: the HTTP status of /separate-stems for this error")


class DownloadInfo(BaseModel):
    """Model for download information"""
    file_id: str
    filename: str
    file_size_mb: float
    content_type: str
    created_at: datetime = Field(description="UTC. The time when the file was stored")


class StatsResponse(BaseModel):
    """Statistics response model"""
    directories: Dict[str, Dict[str, Any]]
    total_files: int
    total_size_mb: float
    cleanup_info: Dict[str, Any]


# The models below only describe responses in the OpenAPI schema. The routes do not use them.

class ErrorDetail(BaseModel):
    """Error of a route"""
    detail: str


class RateLimitError(BaseModel):
    """Error of the rate limiter"""
    error: str


class RequestTimeoutError(BaseModel):
    """Error of the time limit for requests"""
    success: Literal[False]
    error: str
    timeout_seconds: int


class AudioFormat(BaseModel):
    """An audio format that YouTube has for the video"""
    format_id: Optional[str]
    ext: Optional[str]
    acodec: Optional[str]
    abr: Optional[float] = Field(description="Bit rate in kbit/s")
    asr: Optional[int] = Field(description="Sample rate in Hz")
    audio_channels: Optional[int]
    filesize: Optional[int] = Field(description="Bytes")


class VideoInfo(BaseModel):
    """Information about a YouTube video"""
    title: Optional[str]
    duration: Optional[float] = Field(description="Seconds")
    thumbnail: Optional[str]
    uploader: Optional[str]
    upload_date: Optional[str] = Field(description="YYYYMMDD")
    view_count: Optional[int]
    description: Optional[str] = Field(description="The first 500 characters")
    formats_available: int
    audio_formats: List[AudioFormat] = Field(description="Not more than five")


class VideoInfoResponse(BaseModel):
    success: Literal[True]
    info: VideoInfo


class DemucsModel(BaseModel):
    name: str
    description: str
    recommended: bool


class ModelsResponse(BaseModel):
    success: Literal[True]
    models: List[DemucsModel]
    default_model: str


class StemFormat(BaseModel):
    format: str
    description: str
    file_size: str = Field(description="A word such as Large, not a number")
    recommended: bool


class FormatsResponse(BaseModel):
    success: Literal[True]
    formats: List[StemFormat]
    default_format: str


class CleanupResult(BaseModel):
    removed_files: int
    status: Literal["success", "error"]
    error: Optional[str] = Field(None, description="Only when the status is error")


class CleanupResponse(BaseModel):
    success: Literal[True]
    message: str
    details: Dict[str, CleanupResult] = Field(description="One entry for uploads, outputs and temp")


class HealthCheck(BaseModel):
    """One check. The details are only for callers with access to them."""
    model_config = ConfigDict(extra="allow")
    status: str


class HealthResponse(BaseModel):
    status: Literal["healthy", "degraded", "unhealthy"]
    service: str
    timestamp: datetime
    version: str
    checks: Dict[str, HealthCheck]


class DocumentationLinks(BaseModel):
    enabled: bool
    swagger_ui: Optional[str]
    redoc: Optional[str]


class ServiceInfo(BaseModel):
    name: str
    description: str
    version: str
    status: str
    documentation: DocumentationLinks
    endpoints: Dict[str, str]
    features: List[str]
