"""
YouTube to MP3 API routes
"""

import logging
import re
import time
from typing import Optional, Union
from urllib.parse import parse_qs, urlparse
from fastapi import APIRouter, Body, HTTPException, Depends, Query, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app.models.requests import YouTubeToMP3Request
from app.models.responses import RequestTimeoutError, VideoInfoResponse, YouTubeToMP3Response
from app.services.youtube_service import YouTubeService
from app.core.auth import verify_api_key
from app.core.config import settings
from app.core.openapi import errors
from app.core.rate_limit import limit
from app.core.request_guard import guarded_route, json_body_limit
from app.core.metrics import MetricsContext

logger = logging.getLogger(__name__)
# The guard checks the key, the rate limit and the size before the body is read.
router = APIRouter(route_class=guarded_route(json_body_limit))


_YOUTUBE_HOSTS = {
    'youtube.com', 'www.youtube.com', 'm.youtube.com', 'music.youtube.com',
    'youtu.be', 'www.youtu.be',
}
# Query parameters that YouTube adds to normal links. Others are rejected.
_SAFE_QUERY_PARAMS = {
    'v', 'list', 't', 'start', 'end', 'index',
    'feature', 'ab_channel', 'si', 'pp', 'app', 'lc',
}
_VIDEO_ID = re.compile(r'[A-Za-z0-9_-]+')
# Paths that point to one video: /shorts/ID, /live/ID, /embed/ID and /v/ID.
_VIDEO_PATH = re.compile(r'/(?:shorts|live|embed|v)/([A-Za-z0-9_-]+)/?')
# Fields of a yt-dlp format that the client gets. The raw format also has
# signed media URLs, request headers and cookies.
_AUDIO_FORMAT_FIELDS = ('format_id', 'ext', 'acodec', 'abr', 'asr', 'audio_channels', 'filesize')

# A download that fails has the body of a success. The other errors have "detail", but the
# rate limit and the time limit have "error". A generated client can use the first model
# that fits, so the model with more required fields comes first.
_CONVERSION_ERRORS = errors(400, 401, 413, 429, 500) | {
    422: {
        "description": "Invalid request body, a live stream, or a video over a limit",
        "content": {"application/json": {"schema": {"anyOf": [
            {"$ref": "#/components/schemas/YouTubeToMP3Response"},
            {"$ref": "#/components/schemas/HTTPValidationError"},  # no required field
        ]}}},
    },
    502: {"model": YouTubeToMP3Response, "description": "The download from YouTube failed"},
    504: {"model": Union[RequestTimeoutError, YouTubeToMP3Response],
          "description": "The download took too long"},
}

# No indentation: Markdown shows indented lines as code.
_DESCRIPTION = f"""\
Download the audio of a YouTube video and convert it. Requires authentication when enabled.

| Field | Options | Default |
|---|---|---|
| `url` | A link to one video: `youtube.com`, `youtu.be` or `music.youtube.com` | required |
| `audio_quality` | `0` (best quality, largest file) to `10` (lowest quality, smallest file). \
No effect for `wav`, `flac` and `opus` | `{settings.DEFAULT_AUDIO_QUALITY}` |
| `audio_format` | {", ".join(f"`{name}`" for name in settings.SUPPORTED_AUDIO_FORMATS)} \
| `{settings.DEFAULT_AUDIO_FORMAT}` |
| `extract_metadata` | `true` (with title, duration and thumbnail) or `false` | `true` |
"""

_EXAMPLE_URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
# The Swagger UI shows a list of these request bodies.
_EXAMPLES = {
    "mp3_best": {"summary": "MP3, best quality (default)", "value": {
        "url": _EXAMPLE_URL, "audio_quality": 0, "audio_format": "mp3", "extract_metadata": True}},
    "mp3_small": {"summary": "MP3, small file", "value": {
        "url": _EXAMPLE_URL, "audio_quality": 9, "audio_format": "mp3", "extract_metadata": True}},
    "m4a": {"summary": "M4A, medium quality", "value": {
        "url": _EXAMPLE_URL, "audio_quality": 5, "audio_format": "m4a", "extract_metadata": True}},
    "flac": {"summary": "FLAC, lossless", "value": {
        "url": _EXAMPLE_URL, "audio_format": "flac", "extract_metadata": True}},
    "no_metadata": {"summary": "MP3 without the video metadata", "value": {
        "url": _EXAMPLE_URL, "audio_format": "mp3", "extract_metadata": False}},
}


def canonical_video_url(url: str) -> Optional[str]:
    """
    Return https://www.youtube.com/watch?v=<id> for a link to one YouTube video

    Checks the scheme, the host name (not a substring), the video ID and the
    query parameter names. Returns None for all other links. Playlist, channel
    and search pages fail, because yt-dlp would process every video in them.

    Give only the returned URL to yt-dlp. yt-dlp can read the client URL in a
    different way, for example /embed/videoseries?list=ID is a playlist.
    """
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ('http', 'https'):
            return None
        if parsed.hostname not in _YOUTUBE_HOSTS:
            return None

        for param in parsed.query.split('&'):
            if param and param.split('=')[0] not in _SAFE_QUERY_PARAMS:
                return None

        if 'youtu.be' in parsed.hostname:
            # youtu.be format: /VIDEO_ID
            video_id = parsed.path[1:]
        elif parsed.path == '/watch':
            video_ids = parse_qs(parsed.query).get('v', [])
            video_id = video_ids[0] if len(video_ids) == 1 else ''
        else:
            match = _VIDEO_PATH.fullmatch(parsed.path)
            video_id = match.group(1) if match else ''

        # "videoseries" is the YouTube name for an embedded playlist, not a video ID.
        if not _VIDEO_ID.fullmatch(video_id) or video_id == 'videoseries':
            return None
        return f"https://www.youtube.com/watch?v={video_id}"
    except Exception:
        return None


def validate_youtube_url(url: str) -> bool:
    """True when the URL points to one YouTube video."""
    return canonical_video_url(url) is not None


@router.post(
    "/youtube-to-mp3",
    response_model=YouTubeToMP3Response,
    summary="Convert YouTube video to MP3",
    description=_DESCRIPTION,
    responses=_CONVERSION_ERRORS,
    dependencies=[Depends(verify_api_key)]
)
@limit(settings.RATE_LIMIT_HEAVY_OPERATIONS)
async def youtube_to_mp3(
    request: Request,
    youtube_request: YouTubeToMP3Request = Body(openapi_examples=_EXAMPLES)
) -> YouTubeToMP3Response:
    """
    Convert YouTube video to MP3
    
    - **url**: YouTube video URL (required)
    - **audio_quality**: Audio quality from 0 (best) to 10 (worst)
    - **audio_format**: Output audio format (mp3, m4a, wav, flac, etc.)
    - **extract_metadata**: Whether to extract video metadata
    
    Returns the converted audio file information and download URL.
    """
    try:
        # Validate YouTube URL format
        video_url = canonical_video_url(str(youtube_request.url))
        if video_url is None:
            raise HTTPException(
                status_code=400,
                detail="Invalid YouTube URL"
            )

        # The time limit includes the wait for a worker thread.
        started_at = time.monotonic()
        youtube_service = YouTubeService()

        job = {
            'url': video_url,
            'audio_quality': youtube_request.audio_quality,
            'audio_format': youtube_request.audio_format,
            'extract_metadata': youtube_request.extract_metadata,
        }
        result = await run_in_threadpool(youtube_service.find_stored_audio, **job)
        if result is None:
            # Download the audio with metrics tracking
            with MetricsContext("youtube_download") as metrics:
                # download_audio is blocking (yt-dlp, ffmpeg). Run it in a worker thread
                # so the event loop keeps serving other requests.
                result = await run_in_threadpool(
                    youtube_service.download_audio, **job, started_at=started_at
                )
                if not result['success']:
                    metrics.record_failure()
        
        if not result['success']:
            # 502: the upstream download failed. 422: the video is over a limit.
            # 504: the download took too long.
            # Keep the same body shape as a success.
            return JSONResponse(
                status_code=result.get('status_code', 502),
                content=YouTubeToMP3Response(
                    success=False,
                    error=result.get('error', 'Unknown error occurred')
                ).model_dump()
            )
        
        # Generate download URL
        download_url = f"/api/v1/download/{result['file_id']}"
        
        # The periodic cleanup job removes the file after FILE_RETENTION_HOURS.

        return YouTubeToMP3Response(
            success=True,
            message="Audio downloaded and converted successfully",
            file_id=result['file_id'],
            filename=result['filename'],
            file_size_mb=result['file_size_mb'],
            metadata=result.get('metadata'),
            download_url=download_url,
            cached=result.get('cached', False)
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error in youtube_to_mp3: {type(e).__name__}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Internal server error"
        )


@router.get(
    "/youtube-info",
    summary="Get YouTube video information",
    description="Extract metadata from a YouTube video without downloading. Requires authentication when enabled.",
    responses={200: {"model": VideoInfoResponse}} | errors(400, 401, 429),
    dependencies=[Depends(verify_api_key)]
)
@limit(settings.RATE_LIMIT_LIGHT_OPERATIONS)
async def get_youtube_info(
    request: Request,
    url: str = Query(description="Link to one YouTube video: youtube.com, youtu.be or music.youtube.com",
                     examples=[_EXAMPLE_URL])
):
    """
    Get YouTube video information without downloading
    
    - **url**: YouTube video URL
    
    Returns video metadata including title, duration, thumbnail, etc.
    """
    try:
        # Validate YouTube URL format
        video_url = canonical_video_url(url)
        if video_url is None:
            raise HTTPException(
                status_code=400,
                detail="Invalid YouTube URL"
            )

        import yt_dlp
        from app.services.youtube_service import build_cookie_opts

        opts = {'quiet': True, 'noplaylist': True, 'socket_timeout': settings.YOUTUBE_SOCKET_TIMEOUT}
        opts.update(build_cookie_opts())

        def _extract():
            with yt_dlp.YoutubeDL(opts) as ydl:
                return ydl.extract_info(video_url, download=False)

        # yt-dlp blocks. Run it in a worker thread.
        info = await run_in_threadpool(_extract)

        return {
            "success": True,
            "info": {
                "title": info.get('title'),
                "duration": info.get('duration'),
                "thumbnail": info.get('thumbnail'),
                "uploader": info.get('uploader'),
                "upload_date": info.get('upload_date'),
                "view_count": info.get('view_count'),
                "description": info.get('description', '')[:500] if info.get('description') else None,
                "formats_available": len(info.get('formats', [])),
                "audio_formats": [
                    {field: f.get(field) for field in _AUDIO_FORMAT_FIELDS}
                    for f in info.get('formats', [])
                    if f.get('acodec') != 'none' and f.get('vcodec') == 'none'
                ][:5]  # Show first 5 audio formats
            }
        }

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting YouTube info: {type(e).__name__}", exc_info=True)
        raise HTTPException(
            status_code=400,
            detail="Failed to extract video information"
        )
