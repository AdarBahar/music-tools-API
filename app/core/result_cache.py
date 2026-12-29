"""Find the stored result of an equal, earlier job.

Each entry is a small JSON file in OUTPUT_DIR/.cache. Thus all API processes share
the entries, a restart keeps them, and the periodic cleanup removes them.
"""

import hashlib
import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from app.core.config import settings

logger = logging.getLogger(__name__)

DIRECTORY = ".cache"


def file_hash(path: Path) -> str:
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def cache_key(operation: str, **inputs: Any) -> str:
    """Return a key for all inputs that change the result."""
    text = json.dumps([operation, inputs], sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def _entry_path(key: str) -> Path:
    return settings.OUTPUT_DIR / DIRECTORY / f"{key}.json"


def _max_age_seconds() -> float:
    """The client needs time for the download before the cleanup removes the files."""
    retention = settings.FILE_RETENTION_HOURS * 3600
    return retention - min(3600, retention / 2)


def find_result(key: str) -> Optional[dict]:
    """Return {"files": {name: Path}, "data": ...}, or None if a file is missing or too old."""
    if not settings.ENABLE_RESULT_CACHE:
        return None
    try:
        entry = json.loads(_entry_path(key).read_text())
        files = {name: settings.OUTPUT_DIR / path for name, path in entry["files"].items()}
        now = time.time()
        for path in files.values():
            stored_at = path.stat().st_mtime
            if now - stored_at > _max_age_seconds():
                return None
            # The storage limit keeps the results with the newest last use.
            os.utime(path, (now, stored_at))
        return {"files": files, "data": entry["data"]}
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        logger.warning(f"Ignored a cache entry that cannot be read: {type(e).__name__}")
        return None


def save_result(key: str, files: dict[str, Path], data: Any = None) -> None:
    """Store the entry. An error must not fail the job."""
    if not settings.ENABLE_RESULT_CACHE:
        return
    try:
        path = _entry_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "files": {name: str(Path(file).relative_to(settings.OUTPUT_DIR)) for name, file in files.items()},
            "data": data,
        }
        # A different process must not read a part of the file.
        with tempfile.NamedTemporaryFile("w", dir=path.parent, suffix=".tmp", delete=False) as f:
            json.dump(entry, f)
        os.replace(f.name, path)
    except (OSError, ValueError, TypeError) as e:
        logger.warning(f"Failed to store a cache entry: {e}")
