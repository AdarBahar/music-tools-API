"""
File download API routes
"""

import uuid
import logging
from datetime import datetime, timezone
from pathlib import Path
from fastapi import APIRouter, HTTPException, Depends, Path as PathParam, Request
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.rate_limit import limit
from app.core.filenames import display_name
from app.core.cleanup import get_directory_stats, cleanup_all_directories
from app.models.responses import CleanupResponse, DownloadInfo, StatsResponse
from app.core.auth import verify_api_key
from app.core.openapi import AUDIO_FILE, errors

logger = logging.getLogger(__name__)
router = APIRouter()

_FILE_ID = PathParam(description="The file_id from /youtube-to-mp3")


def _find_stored_files(file_id: str, output_dir: Path) -> list:
    """Find stored files for a file ID in the output directory.

    YouTube files are stored directly in the output directory, and the name
    starts with the file ID. A direct pattern lookup replaces a scan of the
    full directory tree. The ID is converted to the canonical UUID form first,
    so no glob character can enter the pattern.
    """
    canonical_id = str(uuid.UUID(file_id))
    found = []
    for file_path in output_dir.glob(f"{canonical_id}*"):
        if file_path.is_file():
            # Verify the path is within output_dir (prevent traversal)
            _ensure_path_within_directory(file_path, output_dir)
            found.append(file_path)
    return found


def _validate_uuid(value: str, param_name: str = "identifier") -> None:
    """
    Validate that a string is a valid UUID format

    Args:
        value: String to validate
        param_name: Name of parameter for error message

    Raises:
        HTTPException: If value is not a valid UUID
    """
    try:
        uuid.UUID(value)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid {param_name} format"
        )


def _validate_filename(filename: str) -> None:
    """
    Validate filename to prevent path traversal

    Args:
        filename: Filename to validate

    Raises:
        HTTPException: If filename contains path traversal attempts
    """
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(
            status_code=400,
            detail="Invalid filename"
        )


def _ensure_path_within_directory(file_path: Path, allowed_dir: Path) -> None:
    """
    Ensure a file path is within the allowed directory

    Args:
        file_path: Path to validate
        allowed_dir: Directory that file should be within

    Raises:
        HTTPException: If path is outside allowed directory
    """
    try:
        file_path.resolve().relative_to(allowed_dir.resolve())
    except ValueError:
        raise HTTPException(
            status_code=404,
            detail="File not found"
        )


@router.get(
    "/download/{file_id}",
    summary="Download converted audio file",
    description="Download a converted audio file by its file ID. Requires authentication when enabled.",
    response_class=FileResponse,
    responses=AUDIO_FILE | errors(400, 401, 404, 429, 500),
    dependencies=[Depends(verify_api_key)]
)
@limit(settings.RATE_LIMIT_LIGHT_OPERATIONS)
async def download_file(request: Request, file_id: str = _FILE_ID):
    """
    Download a converted audio file

    - **file_id**: Unique identifier for the file (UUID format)

    Returns the audio file for download.
    """
    try:
        # Validate file_id is a valid UUID format
        _validate_uuid(file_id, "file_id")

        output_dir = settings.OUTPUT_DIR

        # Look for files that start with the file_id (not just contain it)
        matching_files = _find_stored_files(file_id, output_dir)

        if not matching_files:
            raise HTTPException(
                status_code=404,
                detail="File not found"
            )

        # Use the first matching file
        file_path = matching_files[0]

        # Determine content type based on file extension
        content_type = _get_content_type(file_path.suffix)


        return FileResponse(
            path=str(file_path),
            filename=display_name(file_path.name, file_id),
            media_type=content_type
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error downloading file: {type(e).__name__}")
        raise HTTPException(
            status_code=500,
            detail="Internal server error"
        )


# This route must stay before /download/{job_id}/{filename}. The router matches in order.
@router.get(
    "/download/{file_id}/info",
    response_model=DownloadInfo,
    summary="Get file information",
    description="Get information about a downloadable file. Requires authentication when enabled.",
    responses=errors(400, 401, 404, 429, 500),
    dependencies=[Depends(verify_api_key)]
)
@limit(settings.RATE_LIMIT_INFO_OPERATIONS)
async def get_file_info(request: Request, file_id: str = _FILE_ID) -> DownloadInfo:
    """
    Get information about a file

    - **file_id**: Unique identifier for the file (UUID format)

    Returns file metadata and information.
    """
    try:
        # Validate file_id is a valid UUID format
        _validate_uuid(file_id, "file_id")

        output_dir = settings.OUTPUT_DIR
        matching_files = _find_stored_files(file_id, output_dir)

        if not matching_files:
            raise HTTPException(
                status_code=404,
                detail="File not found"
            )

        file_path = matching_files[0]
        file_stats = file_path.stat()

        return DownloadInfo(
            file_id=file_id,
            filename=display_name(file_path.name, file_id),
            file_size_mb=round(file_stats.st_size / (1024 * 1024), 2),
            content_type=_get_content_type(file_path.suffix),
            created_at=datetime.fromtimestamp(file_stats.st_mtime, tz=timezone.utc)
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting file info: {type(e).__name__}")
        raise HTTPException(
            status_code=500,
            detail="Internal server error"
        )


@router.get(
    "/download/{job_id}/{filename}",
    summary="Download specific stem file",
    description="Download a specific stem file from a separation job. Requires authentication when enabled.",
    response_class=FileResponse,
    responses=AUDIO_FILE | errors(400, 401, 404, 429, 500),
    dependencies=[Depends(verify_api_key)]
)
@limit(settings.RATE_LIMIT_LIGHT_OPERATIONS)
async def download_stem_file(
    request: Request,
    job_id: str = PathParam(description="The job_id in the result of the separation, not the ID of a job in the queue"),
    filename: str = PathParam(description="The decoded file name of a stem. Write a space, not %20. "
                                              "For example: song - vocals.mp3")
):
    """
    Download a specific stem file

    - **job_id**: Unique identifier for the separation job (UUID format)
    - **filename**: Name of the stem file to download

    Returns the stem file for download.
    """
    try:
        # Validate job_id is a valid UUID format
        _validate_uuid(job_id, "job_id")

        # Validate filename to prevent path traversal
        _validate_filename(filename)

        # Construct and validate path
        file_path = settings.OUTPUT_DIR / job_id / filename

        # Verify path is within OUTPUT_DIR
        _ensure_path_within_directory(file_path, settings.OUTPUT_DIR)

        if not file_path.exists() or not file_path.is_file():
            raise HTTPException(
                status_code=404,
                detail="Stem file not found"
            )

        # Determine content type
        content_type = _get_content_type(file_path.suffix)

        return FileResponse(
            path=str(file_path),
            filename=filename,
            media_type=content_type
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error downloading stem file: {type(e).__name__}")
        raise HTTPException(
            status_code=500,
            detail="Internal server error"
        )


@router.get(
    "/stats",
    response_model=StatsResponse,
    summary="Get storage statistics",
    description="Get statistics about file storage and cleanup status. Requires authentication when enabled.",
    responses=errors(401, 429, 500),
    dependencies=[Depends(verify_api_key)]
)
@limit(settings.RATE_LIMIT_INFO_OPERATIONS)
async def get_storage_stats(request: Request) -> StatsResponse:
    """
    Get storage statistics

    Returns information about file storage, cleanup status, and directory statistics.
    """
    try:
        # Get directory statistics. The directory walk blocks, so use a worker thread.
        directories = {
            "uploads": await run_in_threadpool(get_directory_stats, settings.UPLOAD_DIR),
            "outputs": await run_in_threadpool(get_directory_stats, settings.OUTPUT_DIR),
            "temp": await run_in_threadpool(get_directory_stats, settings.TEMP_DIR)
        }

        # Calculate totals
        total_files = sum(d.get("file_count", 0) for d in directories.values() if isinstance(d, dict))
        total_size_mb = sum(d.get("total_size_mb", 0) for d in directories.values() if isinstance(d, dict))

        # Cleanup info
        cleanup_info = {
            "cleanup_interval_hours": settings.CLEANUP_INTERVAL_HOURS,
            "file_retention_hours": settings.FILE_RETENTION_HOURS,
            "max_file_size_mb": settings.MAX_FILE_SIZE_MB,
            "max_output_size_mb": settings.MAX_OUTPUT_SIZE_MB
        }

        return StatsResponse(
            directories=directories,
            total_files=total_files,
            total_size_mb=round(total_size_mb, 2),
            cleanup_info=cleanup_info
        )

    except Exception as e:
        logger.error(f"Error getting storage stats: {type(e).__name__}")
        raise HTTPException(
            status_code=500,
            detail="Internal server error"
        )


@router.post(
    "/cleanup",
    summary="Trigger manual cleanup",
    description="Manually trigger cleanup of old files. Requires authentication when enabled.",
    responses={200: {"model": CleanupResponse}} | errors(401, 500),
    dependencies=[Depends(verify_api_key)]
)
async def manual_cleanup():
    """
    Manually trigger cleanup of old files

    Removes files older than the configured retention period.
    """
    try:
        # The directory walk blocks. Run it in a worker thread.
        results = await run_in_threadpool(cleanup_all_directories)
        total_removed = sum(r.get("removed_files", 0) for r in results.values())

        return {
            "success": True,
            "message": f"Cleanup completed. Removed {total_removed} files.",
            "details": results
        }

    except Exception as e:
        logger.error(f"Error during manual cleanup: {type(e).__name__}")
        raise HTTPException(
            status_code=500,
            detail="Cleanup failed"
        )


def _get_content_type(file_extension: str) -> str:
    """Get MIME content type for file extension"""
    content_types = {
        '.mp3': 'audio/mpeg',
        '.wav': 'audio/wav',
        '.flac': 'audio/flac',
        '.m4a': 'audio/mp4',
        '.aac': 'audio/aac',
        '.opus': 'audio/opus',
        '.ogg': 'audio/ogg'
    }
    
    return content_types.get(file_extension.lower(), 'application/octet-stream')
