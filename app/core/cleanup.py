"""
File cleanup utilities for managing temporary files and old downloads
"""

import fcntl
import os
import shutil
import stat
import time
import logging
import threading
import uuid
from pathlib import Path
from contextlib import asynccontextmanager, contextmanager, nullcontext

from .config import settings
from .jobs import DIRECTORY as JOBS_DIRECTORY
from .result_cache import DIRECTORY as CACHE_DIRECTORY

logger = logging.getLogger(__name__)

_INTERNAL_DIRECTORIES = (CACHE_DIRECTORY, JOBS_DIRECTORY)


def cleanup_old_files(directory: Path, max_age_hours: int = None) -> int:
    """
    Remove files older than max_age_hours from directory
    
    Args:
        directory: Directory to clean
        max_age_hours: Maximum file age in hours (default: settings.FILE_RETENTION_HOURS)
    
    Returns:
        Number of files removed
    """
    if max_age_hours is None:
        max_age_hours = settings.FILE_RETENTION_HOURS
    
    if not directory.exists():
        return 0
    
    current_time = time.time()
    max_age_seconds = max_age_hours * 3600
    removed_count = 0
    
    try:
        for file_path in directory.rglob("*"):
            if file_path.is_file():
                file_age = current_time - file_path.stat().st_mtime
                if file_age > max_age_seconds:
                    try:
                        file_path.unlink()
                        removed_count += 1
                        logger.debug(f"Removed old file: {file_path}")
                    except OSError as e:
                        logger.warning(f"Failed to remove file {file_path}: {e}")
        
        # Remove empty directories
        for dir_path in directory.rglob("*"):
            if dir_path.is_dir() and not any(dir_path.iterdir()):
                try:
                    dir_path.rmdir()
                    logger.debug(f"Removed empty directory: {dir_path}")
                except OSError:
                    pass  # Directory might not be empty due to race conditions
                    
    except Exception as e:
        logger.error(f"Error during cleanup of {directory}: {e}")
    
    return removed_count


# The client gets the download link at the end of the job, so it needs time to use it.
# This also protects the directory of a job that is not complete.
STORAGE_LIMIT_MIN_AGE_SECONDS = 15 * 60
_storage_limit_lock = threading.Lock()


def _is_result(path: Path) -> bool:
    """True for a YouTube file or a stem directory. The names start with a UUID."""
    try:
        return str(uuid.UUID(path.name[:36])) == path.name[:36]
    except ValueError:
        return False


def _size_and_last_use(path: Path) -> tuple[int, float]:
    """Return the bytes and the time of the last read or write."""
    size, last_use = 0, 0.0
    # rglob does not go into linked directories, but it would follow `path` itself.
    for file_path in [path] if path.is_symlink() else [path, *path.rglob("*")]:
        try:
            stats = file_path.lstat()
        except FileNotFoundError:
            continue  # removed since the directory was read
        if not stat.S_ISDIR(stats.st_mode):
            size += stats.st_size
            # The atime of a directory changes when a tool lists it, so only files count.
            last_use = max(last_use, stats.st_atime)
        last_use = max(last_use, stats.st_mtime)
    return size, last_use


@contextmanager
def _storage_lock():
    """Let one thread of one API process remove results. The lock ends with its process."""
    with _storage_limit_lock:
        directory = os.open(settings.OUTPUT_DIR, os.O_RDONLY)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX)
            yield
        finally:
            os.close(directory)


def enforce_storage_limit() -> int:
    """Remove the results with the oldest last use until OUTPUT_DIR fits MAX_OUTPUT_SIZE_MB.

    Returns:
        Number of results removed. All stems of one job are one result.
    """
    limit = settings.MAX_OUTPUT_SIZE_MB * 1024 * 1024
    if not limit or not settings.OUTPUT_DIR.exists():
        return 0

    removed = 0
    with _storage_lock():
        entries = [(path, *_size_and_last_use(path)) for path in settings.OUTPUT_DIR.iterdir()]
        total = sum(size for _, size, _ in entries)
        newest = time.time() - STORAGE_LIMIT_MIN_AGE_SECONDS
        for path, size, last_use in sorted(entries, key=lambda entry: entry[2]):
            if total <= limit:
                break
            if last_use > newest or not _is_result(path):
                continue
            try:
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path)
                else:
                    path.unlink(missing_ok=True)
            except OSError as e:
                logger.warning(f"Failed to remove {path}: {e}")
                continue
            total -= size
            removed += 1
    if removed:
        logger.info(f"Removed {removed} results to keep the storage limit")
    if total > limit:
        logger.warning(f"The output directory has {total // 1024**2} MB. The limit is "
                       f"{settings.MAX_OUTPUT_SIZE_MB} MB, but the other files are too new to remove.")
    return removed


def store_completed() -> None:
    """Keep the storage limit after a new result. An error must not fail the job."""
    try:
        enforce_storage_limit()
    except Exception as e:
        logger.error(f"Failed to check the storage limit: {e}")


def cleanup_all_directories() -> dict:
    """
    Clean up all configured directories
    
    Returns:
        Dictionary with cleanup results
    """
    results = {}
    
    directories_to_clean = [
        (settings.UPLOAD_DIR, "uploads"),
        (settings.OUTPUT_DIR, "outputs"), 
        (settings.TEMP_DIR, "temp")
    ]
    
    for directory, name in directories_to_clean:
        try:
            with _storage_lock() if directory == settings.OUTPUT_DIR else nullcontext():
                removed = cleanup_old_files(directory)
            results[name] = {
                "removed_files": removed,
                "status": "success"
            }
            if removed > 0:
                logger.info(f"Cleaned up {removed} files from {name} directory")
        except Exception as e:
            results[name] = {
                "removed_files": 0,
                "status": "error",
                "error": "Cleanup failed. The server log has the details."
            }
            logger.error(f"Failed to clean {name} directory: {e}")
    
    store_completed()
    return results


def periodic_cleanup():
    """Run periodic cleanup in background thread"""
    while True:
        try:
            logger.info("Starting periodic cleanup...")
            results = cleanup_all_directories()
            total_removed = sum(r.get("removed_files", 0) for r in results.values())
            logger.info(f"Periodic cleanup completed. Removed {total_removed} files total.")
        except Exception as e:
            logger.error(f"Error in periodic cleanup: {e}")
        
        # Sleep for configured interval
        time.sleep(settings.CLEANUP_INTERVAL_HOURS * 3600)


def start_cleanup_scheduler():
    """Start the background cleanup scheduler"""
    cleanup_thread = threading.Thread(target=periodic_cleanup, daemon=True)
    cleanup_thread.start()
    logger.info(f"Started cleanup scheduler (interval: {settings.CLEANUP_INTERVAL_HOURS}h)")


def get_directory_stats(directory: Path) -> dict:
    """
    Get statistics about a directory
    
    Args:
        directory: Directory to analyze
        
    Returns:
        Dictionary with directory statistics
    """
    if not directory.exists():
        return {
            "exists": False,
            "file_count": 0,
            "total_size_mb": 0,
            "oldest_file_age_hours": 0
        }
    
    file_count = 0
    total_size = 0
    oldest_time = time.time()
    current_time = time.time()
    
    try:
        for file_path in directory.rglob("*"):
            if file_path.is_file() and file_path.parent.name not in _INTERNAL_DIRECTORIES:
                file_stats = file_path.stat()
                file_count += 1
                total_size += file_stats.st_size
                oldest_time = min(oldest_time, file_stats.st_mtime)
    except Exception as e:
        logger.error(f"Error getting stats for {directory}: {e}")
        return {"error": "Not available. The server log has the details."}
    
    oldest_age_hours = (current_time - oldest_time) / 3600 if file_count > 0 else 0
    
    return {
        "exists": True,
        "file_count": file_count,
        "total_size_mb": round(total_size / (1024 * 1024), 2),
        "oldest_file_age_hours": round(oldest_age_hours, 2)
    }


@asynccontextmanager
async def temp_file_manager(file_path: str):
    """
    Context manager for temporary file cleanup
    
    Ensures files are cleaned up immediately after processing,
    even if exceptions occur during processing.
    
    Args:
        file_path: Path to temporary file
        
    Usage:
        async with temp_file_manager("/path/to/temp/file") as path:
            # Process file
            pass
        # File is automatically cleaned up here
    """
    try:
        yield file_path
    finally:
        try:
            file_path_obj = Path(file_path)
            if file_path_obj.exists():
                file_path_obj.unlink(missing_ok=True)
                logger.debug(f"Cleaned up temporary file: {file_path}")
        except Exception as e:
            logger.warning(f"Failed to cleanup temporary file {file_path}: {e}")
