"""The stop of the server also stops Demucs."""

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import psutil
import pytest

from app.core.memory_management import ProcessResourceManager, ServerStoppingError
from test_stems import WAV

ROOT = Path(__file__).resolve().parent.parent
SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]


def test_stop_all_stops_running_processes_and_refuses_new_ones():
    manager = ProcessResourceManager()
    process = manager.start(SLEEP, "test")
    manager.stop_all()
    process.communicate(timeout=5)
    assert process.returncode == -signal.SIGKILL
    with pytest.raises(ServerStoppingError):
        manager.start(SLEEP, "test")


def _wait_for(check, seconds=15):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if result := check():
            return result
        time.sleep(0.05)
    raise AssertionError("The time is over")


def test_sigterm_stops_demucs_and_the_client_gets_503(tmp_path, auth):
    """A real server and a "demucs" module that runs for a minute."""
    package = tmp_path / "demucs"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "api.py").write_text("import time; time.sleep(60)")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:app", "--port", str(port)], cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(tmp_path), "ENABLE_RATE_LIMITING": "false"},
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    client = None
    try:
        url = f"http://127.0.0.1:{port}"

        def ready():
            try:
                return httpx.get(f"{url}/").status_code == 200
            except httpx.TransportError:
                return False

        _wait_for(ready)
        (tmp_path / "a.wav").write_bytes(WAV)
        client = subprocess.Popen(
            [sys.executable, "-c", "import httpx, sys; r = httpx.post(sys.argv[1], headers={'X-API-Key':"
             " sys.argv[2]}, files={'file': open(sys.argv[3], 'rb')}, timeout=60); print(r.status_code, r.text)",
             f"{url}/api/v1/separate-stems", auth["X-API-Key"], str(tmp_path / "a.wav")],
            stdout=subprocess.PIPE, text=True)
        demucs = _wait_for(lambda: [p for p in psutil.Process(server.pid).children()
                                    if "app.core.demucs_process" in p.cmdline()])
        server.send_signal(signal.SIGTERM)
        server.wait(timeout=10)
        answer = client.communicate(timeout=10)[0]
        assert answer.startswith("503 ") and "The server stopped" in answer
        assert not demucs[0].is_running()
    finally:
        for process in (client, server):
            if process and process.poll() is None:
                process.kill()
