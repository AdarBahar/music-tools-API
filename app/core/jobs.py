"""A queue for long jobs in this API process, and the state of each job.

The state is a small JSON file in OUTPUT_DIR/.jobs. Thus each API process can answer
a status request, and the periodic cleanup removes old states. The queue itself is
in memory: a job that waits or runs is lost when its API process stops.
"""

import asyncio
import json
import logging
import os
import socket
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import psutil

from app.core.config import settings
from app.core.request_id import request_id

logger = logging.getLogger(__name__)

DIRECTORY = ".jobs"
STOPPED = "The server stopped before the job was complete. Send the request again."

# Runs the job. It gets a function that stores a progress value from 0 to 1.
# It returns the fields of the final state: status, result, error and status_code.
JobFunction = Callable[[Callable[[float], None]], Awaitable[dict]]


class QueueFullError(RuntimeError):
    """Raised when MAX_QUEUED_JOBS jobs already wait."""


def _start_time(pid: int) -> float:
    """Return a value that identifies the start. Raises psutil.NoSuchProcess."""
    try:
        # Ticks since the boot. create_time() on Linux changes when the system clock is set.
        return int(Path(f"/proc/{pid}/stat").read_bytes().rpartition(b")")[2].split()[19])
    except (FileNotFoundError, ProcessLookupError):
        return psutil.Process(pid).create_time()  # a Mac has no /proc


def _this_process() -> list:
    # A new container uses the same process ID again, so the start time is necessary.
    return [socket.gethostname(), os.getpid(), _start_time(os.getpid())]


def _owner_is_gone(owner: list) -> bool:
    host, pid, started = owner
    if host != socket.gethostname():
        # A new container has a new name. Its old jobs cannot continue.
        return True
    try:
        return _start_time(pid) != started
    except psutil.NoSuchProcess:
        return True


def _path(job_id: str) -> Path:
    return settings.OUTPUT_DIR / DIRECTORY / f"{uuid.UUID(job_id)}.json"


def _write(job: dict) -> None:
    path = _path(job["job_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    # A different process must not read a part of the file.
    with tempfile.NamedTemporaryFile("w", dir=path.parent, suffix=".tmp", delete=False) as f:
        json.dump(job, f)
    os.replace(f.name, path)


def read_job(job_id: str) -> Optional[dict]:
    """Return the state of a job, or None. `job_id` must be a UUID. Blocks for a short time."""
    try:
        job = json.loads(_path(job_id).read_text())
    except FileNotFoundError:
        return None
    if job["status"] in ("queued", "running") and _owner_is_gone(job["owner"]):
        job.update(status="failed", error=STOPPED, status_code=503)
    return job


class JobQueue:
    """Runs MAX_CONCURRENT_OPERATIONS jobs at one time, in the order of their arrival."""

    def __init__(self) -> None:
        self._waiting: asyncio.Queue = asyncio.Queue()
        self._runners: list[asyncio.Task] = []

    def start(self) -> None:
        self._waiting = asyncio.Queue()
        self._runners = [asyncio.create_task(self._run_jobs())
                         for _ in range(settings.MAX_CONCURRENT_OPERATIONS)]

    async def stop(self) -> None:
        """End the running jobs, which the stop of Demucs makes short, and fail the others."""
        waiting = []
        while not self._waiting.empty():
            waiting.append(self._waiting.get_nowait())
        for _ in self._runners:
            self._waiting.put_nowait(None)
        await asyncio.gather(*self._runners, return_exceptions=True)
        for job, _, on_end, _ in waiting:
            await self._finish(job, {"status": "failed", "error": STOPPED, "status_code": 503}, on_end)

    def check_space(self) -> None:
        """Raise QueueFullError when the queue takes no more jobs."""
        if self._waiting.qsize() >= settings.MAX_QUEUED_JOBS:
            raise QueueFullError()

    async def add(self, run: JobFunction, on_end: Callable[[], None]) -> dict:
        """Put a job at the end of the queue. on_end always runs after the job."""
        try:
            self.check_space()
            job: dict[str, Any] = {
                "job_id": str(uuid.uuid4()), "status": "queued", "progress": 0.0,
                "created_at": datetime.now(timezone.utc).isoformat(), "owner": _this_process(),
            }
            # Without an await before put_nowait, the number of jobs cannot pass the limit.
            _write(job)
            self._waiting.put_nowait((job, run, on_end, request_id.get()))
        except BaseException:
            on_end()
            raise
        return job

    async def _finish(self, job: dict, end: dict, on_end: Callable[[], None]) -> None:
        try:
            on_end()
        except Exception as e:
            logger.error(f"Failed to clean up after job {job['job_id']}: {e}")
        job.update(end)
        try:
            await asyncio.to_thread(_write, job)
        except OSError as e:
            logger.error(f"Failed to store the end of job {job['job_id']}: {e}")

    async def _run_jobs(self) -> None:
        while (entry := await self._waiting.get()) is not None:
            job, run, on_end, job_request_id = entry
            request_id.set(job_request_id)  # for the log. This task has its own context.
            end = {"status": "failed", "error": "Internal server error", "status_code": 500}
            try:
                job["status"] = "running"
                await asyncio.to_thread(_write, job)

                def store_progress(value: float) -> None:
                    job["progress"] = round(value, 2)
                    _write(job)

                end = await run(store_progress)
            except Exception:
                logger.exception(f"Job {job['job_id']} failed")
            await self._finish(job, end, on_end)


job_queue = JobQueue()
