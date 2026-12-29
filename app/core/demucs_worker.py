"""Run jobs in Demucs processes that stay alive between jobs."""

import json
import logging
import queue
import subprocess
import sys
import threading
import time
from collections import deque
from contextvars import Context
from pathlib import Path
from typing import Callable, Optional

from app.core.config import settings
from app.core.memory_management import process_manager

logger = logging.getLogger(__name__)

APP_ROOT = Path(__file__).resolve().parent.parent.parent


class DemucsError(RuntimeError):
    """Raised when Demucs fails. The text has server paths. Do not send it to a client."""


class _Worker:
    """One Demucs process."""

    def __init__(self) -> None:
        idle = str(settings.DEMUCS_IDLE_SECONDS)
        # The process does many jobs. An empty context keeps the request ID of the
        # first one out of the log lines of the memory monitor.
        self.process = Context().run(
            process_manager.start,
            [sys.executable, "-m", "app.core.demucs_process", idle], "demucs",
            stdin=subprocess.PIPE, cwd=APP_ROOT, errors="replace")
        self._events: queue.Queue = queue.Queue()
        self._errors: deque = deque(maxlen=50)
        threading.Thread(target=self._read_events, daemon=True).start()
        threading.Thread(target=self._read_errors, daemon=True).start()

    def _read_events(self) -> None:
        try:
            for line in self.process.stdout:
                self._events.put(json.loads(line))
        except ValueError:
            logger.error("The Demucs process stopped in the middle of an event")
        finally:
            self._events.put({"event": "stopped"})

    def _read_errors(self) -> None:
        # The process stops when nobody reads a full pipe.
        self._errors.extend(self.process.stderr)

    def send(self, job: dict) -> bool:
        """Return False if the process stopped before it took the job."""
        try:
            self.process.stdin.write(json.dumps(job) + "\n")
            self.process.stdin.flush()
        except OSError:
            return False
        event = self._events.get()
        if event["event"] != "started":
            self._events.put(event)  # wait() makes the error from it
            return False
        return True

    def wait(self, timeout: float, on_progress: Optional[Callable[[float], None]]) -> None:
        deadline = time.monotonic() + timeout
        while True:
            try:
                event = self._events.get(timeout=max(deadline - time.monotonic(), 0))
            except queue.Empty:
                self.stop()
                raise subprocess.TimeoutExpired("demucs", timeout)
            if event["event"] == "done":
                return
            if event["event"] == "failed":
                raise DemucsError(event["error"])
            if event["event"] == "stopped":
                self.process.wait()
                time.sleep(0.1)  # for the last lines of stderr
                raise DemucsError(f"The process stopped with the code {self.process.returncode}: "
                                  + "".join(self._errors))
            if on_progress:
                try:
                    on_progress(event["value"])
                except Exception as e:  # the separation is more important
                    logger.warning(f"Failed to report the progress: {e}")

    def stop(self) -> None:
        self.process.kill()
        self.process.wait()


class DemucsWorkers:
    """The processes that wait for a job. operation_limiter limits the jobs at one time."""

    def __init__(self) -> None:
        self._idle: list[_Worker] = []
        self._lock = threading.Lock()

    def _take(self) -> Optional[_Worker]:
        with self._lock:
            while self._idle:
                worker = self._idle.pop()
                if worker.process.poll() is None:
                    return worker
        return None

    def separate(self, audio: Path, model: str, output: Path, timeout: float,
                 on_progress: Optional[Callable[[float], None]] = None) -> None:
        """Write <stem>.wav files to `output`. Blocks, so call it in a worker thread.

        Raises:
            subprocess.TimeoutExpired: after `timeout` seconds
            DemucsError: Demucs failed
            ServerStoppingError: the server stops
        """
        job = {"audio": str(audio), "model": model, "output": str(output)}
        worker = self._take()
        # A process can reach its idle limit at the moment when it gets the job.
        if worker is None or not worker.send(job):
            worker = _Worker()
            if not worker.send(job):
                worker.wait(10, None)  # raises the error with the text of stderr
        try:
            worker.wait(timeout, on_progress)
        finally:
            # After a failed job, for example a damaged file, the process can do the next one.
            if worker.process.poll() is None:
                with self._lock:
                    self._idle.append(worker)


demucs_workers = DemucsWorkers()
