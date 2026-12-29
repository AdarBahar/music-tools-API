"""
YouTube download service using yt-dlp
"""

import os
import uuid
import logging
import tempfile
import shutil
import time
from pathlib import Path
from typing import Optional, Dict, Any, Callable

import yt_dlp
from yt_dlp.utils import DownloadCancelled, DownloadError, ExtractorError

from app.core.cleanup import store_completed
from app.core.config import settings
from app.core.result_cache import cache_key, find_result, save_result
from app.core.filenames import display_name, truncate_utf8
from app.models.responses import VideoMetadata

logger = logging.getLogger(__name__)


def build_cookie_opts() -> Dict[str, Any]:
    """Return yt-dlp cookie options from the settings.

    A cookies file is used when it exists. A browser profile is used only when
    YOUTUBE_COOKIES_FROM_BROWSER is set. The default is no cookies, because a
    server has no browser profile and yt-dlp raises an error without one.
    """
    if settings.YOUTUBE_COOKIES_FILE:
        cookies_path = Path(settings.YOUTUBE_COOKIES_FILE)
        if cookies_path.exists():
            return {'cookiefile': str(cookies_path)}
        logger.warning(f"Configured cookies file not found: {settings.YOUTUBE_COOKIES_FILE}")
    if settings.YOUTUBE_COOKIES_FROM_BROWSER:
        return {'cookiesfrombrowser': (settings.YOUTUBE_COOKIES_FROM_BROWSER, None)}
    return {}


class DownloadLimitError(DownloadCancelled):
    """Raised when a video is over a configured limit. yt-dlp lets it pass."""


class DownloadTimeoutError(DownloadCancelled):
    """Raised when one job uses more than YOUTUBE_DOWNLOAD_TIMEOUT."""


def deadline_check(seconds: float, started_at: Optional[float] = None) -> Callable[..., None]:
    """Return a function that raises `seconds` after `started_at` (default: now).

    The function is also a yt-dlp hook.

    A worker thread cannot be cancelled, so the job must check the time itself.
    """
    deadline = (time.monotonic() if started_at is None else started_at) + seconds

    def check(status: Optional[Dict[str, Any]] = None) -> None:
        if time.monotonic() > deadline:
            raise DownloadTimeoutError(f"The download took more than {seconds} seconds")

    return check


def check_video_limits(info: Dict[str, Any]) -> None:
    """Refuse playlists, live streams and long videos before the download."""
    if info.get('_type', 'video') != 'video' or 'entries' in info:
        raise DownloadLimitError("The URL must point to one video")
    # yt-dlp usually raises an error for an upcoming stream, because it has no
    # formats yet. The route then returns 502 with the start time from yt-dlp.
    if info.get('is_live') or info.get('live_status') in ('is_live', 'is_upcoming'):
        raise DownloadLimitError("Live streams are not supported")
    max_minutes = settings.MAX_VIDEO_DURATION_MINUTES
    if max_minutes and (info.get('duration') or 0) > max_minutes * 60:
        raise DownloadLimitError(f"The video is too long. Maximum: {max_minutes} minutes")


def check_download_size(status: Dict[str, Any]) -> None:
    """yt-dlp progress hook: stop a download that is over the size limit."""
    max_mb = settings.MAX_DOWNLOAD_SIZE_MB
    size = max(status.get('total_bytes') or 0, status.get('downloaded_bytes') or 0)
    if max_mb and size > max_mb * 1024 * 1024:
        raise DownloadLimitError(f"The download is too large. Maximum: {max_mb} MB")


def public_error(error: DownloadError) -> str:
    """Return error text that is safe for the client.

    yt-dlp marks the normal errors (private video, removed video) as expected.
    Other errors can contain server paths and stay in the log.
    """
    source = error.__context__
    if isinstance(source, ExtractorError) and source.expected and source.cause is None:
        return f"Download failed: {source.orig_msg}"
    return "Download failed. The server log has the details."


class YouTubeService:
    """Service for downloading YouTube videos and extracting audio"""
    
    def __init__(self):
        self.output_dir = settings.OUTPUT_DIR
        self.temp_dir = settings.TEMP_DIR
    
    @staticmethod
    def _cache_key(url: str, audio_quality: int, audio_format: str, extract_metadata: bool) -> str:
        # Without metadata, the stored file name has no title.
        return cache_key("youtube", url=url, quality=audio_quality, format=audio_format,
                         metadata=extract_metadata)

    def find_stored_audio(
        self, url: str, audio_quality: int, audio_format: str, extract_metadata: bool
    ) -> Optional[Dict[str, Any]]:
        """Return the result of an equal, earlier download, if its file is still there.

        `url` must be the canonical URL. Many different links point to one video.
        """
        found = find_result(self._cache_key(url, audio_quality, audio_format, extract_metadata))
        if not found:
            return None
        path = found["files"]["audio"]
        try:
            size = path.stat().st_size
        except FileNotFoundError:  # removed a moment ago
            return None
        file_id = path.name[:36]
        return {
            'success': True,
            'file_id': file_id,
            'filename': display_name(path.name, file_id),
            'file_path': path,
            'file_size_mb': round(size / (1024 * 1024), 2),
            'metadata': VideoMetadata(**found["data"]) if found["data"] else None,
            'cached': True
        }

    def download_audio(
        self,
        url: str,
        audio_quality: int = 0,
        audio_format: str = "mp3",
        extract_metadata: bool = True,
        started_at: Optional[float] = None
    ) -> Dict[str, Any]:
        """
        Download audio from YouTube URL
        
        Args:
            url: YouTube video URL
            audio_quality: Audio quality (0=best, 10=worst)
            audio_format: Output audio format
            extract_metadata: Whether to extract video metadata
            started_at: time.monotonic() value when the request started. The
                time limit includes the wait for a worker thread.
            
        Returns:
            Dictionary with download results
        """
        file_id = str(uuid.uuid4())
        check_deadline = deadline_check(settings.YOUTUBE_DOWNLOAD_TIMEOUT, started_at)
        
        try:
            # Create temporary directory for this download
            with tempfile.TemporaryDirectory(dir=self.temp_dir) as temp_download_dir:
                
                # Configure yt-dlp options
                output_template = os.path.join(temp_download_dir, f"{file_id}.%(ext)s")
                
                ydl_opts = {
                    'format': 'bestaudio/best',
                    'outtmpl': output_template,
                    'extractaudio': True,
                    'audioformat': audio_format,
                    'audioquality': str(audio_quality),
                    'postprocessors': [{
                        'key': 'FFmpegExtractAudio',
                        'preferredcodec': audio_format,
                        'preferredquality': str(audio_quality),
                    }],
                    'quiet': True,
                    'no_warnings': True,
                    # The file time is the download time. The cleanup and the info route use it.
                    'updatetime': False,
                    'noplaylist': True,  # Download one video even if the URL has a list= parameter
                    'socket_timeout': settings.YOUTUBE_SOCKET_TIMEOUT,
                    'fragment_retries': 3,
                    # yt-dlp skips a failed fragment by default. The audio would have a gap.
                    'skip_unavailable_fragments': False,
                    'retries': 3,
                    'progress_hooks': [check_download_size, check_deadline],
                    'postprocessor_hooks': [check_deadline],
                    # A stalled download calls no progress hook. yt-dlp calls these before a retry.
                    'retry_sleep_functions': {
                        kind: (lambda n: check_deadline())
                        for kind in ('http', 'fragment', 'file_access', 'extractor')
                    },
                }

                ydl_opts.update(build_cookie_opts())
                
                # Extract one time. Check the limits before the download starts.
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    check_deadline()
                    info = ydl.extract_info(url, download=False)
                    check_deadline()
                    check_video_limits(info)
                    metadata = None
                    if extract_metadata:
                        try:
                            metadata = self._extract_metadata(info)
                        except ValueError as e:  # an unusual field must not stop the download
                            logger.warning(f"Failed to read metadata: {e}")
                    ydl.process_ie_result(info, download=True)
                
                # Find the downloaded file
                downloaded_file = self._find_downloaded_file(temp_download_dir, file_id)
                if not downloaded_file:
                    raise FileNotFoundError("Downloaded file not found")
                
                # After the time limit no client waits for the file. Do not store it.
                check_deadline()

                # Move to output directory with proper filename
                # The stored name starts with file_id so the download route can find it.
                final_filename = self._generate_filename(metadata, file_id, audio_format)
                final_path = self.output_dir / final_filename
                
                # Ensure output directory exists
                self.output_dir.mkdir(parents=True, exist_ok=True)
                
                # Move file to final location (handles cross-device moves)
                shutil.move(downloaded_file, final_path)
                
                # Get file size
                file_size_mb = final_path.stat().st_size / (1024 * 1024)
                store_completed()
                save_result(
                    self._cache_key(url, audio_quality, audio_format, extract_metadata),
                    {"audio": final_path},
                    metadata.model_dump() if metadata else None
                )
                
                return {
                    'success': True,
                    'file_id': file_id,
                    'filename': display_name(final_filename, file_id),
                    'file_path': final_path,
                    'file_size_mb': round(file_size_mb, 2),
                    'metadata': metadata
                }
                
        except DownloadTimeoutError as e:
            return self._timeout_result(e)
        except DownloadLimitError as e:
            logger.warning(f"Download refused: {e}")
            return {
                'success': False,
                'error': str(e),
                'status_code': 422
            }
        except DownloadError as e:
            logger.error(f"yt-dlp download error: {e}")
            try:
                check_deadline()  # the last attempt can fail after the time limit
            except DownloadTimeoutError as timeout:
                return self._timeout_result(timeout)
            return {
                'success': False,
                'error': public_error(e)
            }
        except Exception as e:
            logger.error(f"Unexpected error during download: {e}")
            return {
                'success': False,
                'error': "Download failed. The server log has the details."
            }
    
    @staticmethod
    def _timeout_result(error: DownloadTimeoutError) -> Dict[str, Any]:
        logger.warning(f"Download stopped: {error}")
        return {
            'success': False,
            'error': str(error),
            'status_code': 504
        }

    def _extract_metadata(self, info: Dict[str, Any]) -> VideoMetadata:
        """Extract metadata from yt-dlp info"""
        return VideoMetadata(
            title=info.get('title'),
            duration=info.get('duration'),
            thumbnail_url=info.get('thumbnail'),
            uploader=info.get('uploader'),
            upload_date=info.get('upload_date'),
            view_count=info.get('view_count'),
            description=info.get('description', '')[:500] if info.get('description') else None
        )
    
    def _find_downloaded_file(self, directory: str, file_id: str) -> Optional[str]:
        """Find the downloaded file in the directory"""
        for filename in os.listdir(directory):
            if filename.startswith(file_id):
                return os.path.join(directory, filename)
        return None
    
    def _generate_filename(
        self,
        metadata: Optional[VideoMetadata],
        file_id: str,
        audio_format: str
    ) -> str:
        """Generate a safe filename for the downloaded audio"""
        if metadata and metadata.title:
            # Clean the title for use as filename
            safe_title = "".join(c for c in metadata.title if c.isalnum() or c in (' ', '-', '_', '.', '(', ')')).strip()
            # One file name can use 255 bytes at most. Keep room for the ID prefix and the extension.
            prefix = f"{file_id} - "
            budget = 255 - len(prefix.encode("utf-8")) - len(f".{audio_format}".encode("utf-8"))
            safe_title = truncate_utf8(safe_title, min(budget, 200)).strip()
            filename = f"{prefix}{safe_title}.{audio_format}" if safe_title else f"{file_id}.{audio_format}"
        else:
            filename = f"{file_id}.{audio_format}"

        return filename
