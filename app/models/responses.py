"""
Pydantic models for API responses
"""

from typing import Optional, Dict, Any, Literal
from datetime import datetime
from pydantic import BaseModel


class VideoMetadata(BaseModel):
    """Video metadata model"""
    title: Optional[str] = None
    duration: Optional[int] = None  # Duration in seconds
    thumbnail_url: Optional[str] = None
    uploader: Optional[str] = None
    upload_date: Optional[str] = None
    view_count: Optional[int] = None
    description: Optional[str] = None


class YouTubeToMP3Response(BaseModel):
    """Response model for YouTube to MP3 conversion"""
    success: bool
    message: Optional[str] = None
    file_id: Optional[str] = None
    filename: Optional[str] = None
    file_size_mb: Optional[float] = None
    metadata: Optional[VideoMetadata] = None
    download_url: Optional[str] = None
    cached: bool = False  # True for the stored result of an equal, earlier request
    error: Optional[str] = None


class StemFiles(BaseModel):
    """Model for stem file URLs"""
    vocals: Optional[str] = None
    drums: Optional[str] = None
    bass: Optional[str] = None
    other: Optional[str] = None


class StemSeparationResponse(BaseModel):
    """Response model for stem separation"""
    success: bool
    message: Optional[str] = None
    job_id: Optional[str] = None
    stems: Optional[StemFiles] = None
    processing_time_seconds: Optional[float] = None
    cached: bool = False  # True for the stored result of an equal, earlier request
    error: Optional[str] = None


class JobResponse(BaseModel):
    """State of a job in the queue"""
    job_id: str
    status: Literal["queued", "running", "completed", "failed"]
    progress: float  # 0 to 1
    created_at: datetime  # UTC
    status_url: str
    result: Optional[StemSeparationResponse] = None  # when the status is "completed"
    error: Optional[str] = None  # when the status is "failed"
    status_code: Optional[int] = None  # the HTTP status of the direct route for this error


class DownloadInfo(BaseModel):
    """Model for download information"""
    file_id: str
    filename: str
    file_size_mb: float
    content_type: str
    created_at: datetime  # UTC, ISO 8601 in the JSON output


class StatsResponse(BaseModel):
    """Statistics response model"""
    directories: Dict[str, Dict[str, Any]]
    total_files: int
    total_size_mb: float
    cleanup_info: Dict[str, Any]
