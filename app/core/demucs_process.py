"""The Demucs process. demucs_worker.py starts it with "python -m app.core.demucs_process".

It keeps the last model in memory. Thus the next job does not load torch and the
model again. It reads one JSON object for each job from stdin, and writes one JSON
object for each event to stdout:

    {"audio": path, "model": name, "output": directory}
    {"event": "started"}, {"event": "progress", "value": 0.5},
    {"event": "done"} or {"event": "failed", "error": traceback}
"""

import json
import os
import queue
import sys
import threading
import traceback
from pathlib import Path


def progress_of(info: dict) -> float:
    """Return the part of the work that is complete when Demucs starts a segment."""
    part = min(info["segment_offset"] / max(info["audio_length"], 1), 1)
    return (info["model_idx_in_bag"] + part) / max(info["models"], 1)


def main(idle_seconds: float) -> None:
    events = os.fdopen(os.dup(1), "w", buffering=1)
    os.dup2(2, 1)  # Demucs and its libraries can print. Only events go to the real stdout.
    jobs: queue.Queue = queue.Queue()

    def read_jobs() -> None:
        for line in sys.stdin:
            jobs.put(json.loads(line))
        os._exit(0)  # the API is gone, so nobody waits for the result

    threading.Thread(target=read_jobs, daemon=True).start()

    def send(event: str, **data) -> None:
        events.write(json.dumps({"event": event, **data}) + "\n")

    separator, loaded_model, options = None, None, None
    wait_seconds = 60.0  # the API sends the first job immediately
    while True:
        try:
            job = jobs.get(timeout=wait_seconds)
        except queue.Empty:
            os._exit(0)
        send("started")
        wait_seconds = idle_seconds
        try:
            from demucs.api import Separator, save_audio
            from demucs.separate import get_parser

            options = options or get_parser().parse_args([])  # the defaults of the command line
            if job["model"] != loaded_model:
                separator, loaded_model = None, None  # free the memory of the old model first
                separator = Separator(
                    model=job["model"], device=options.device, shifts=options.shifts,
                    overlap=options.overlap, split=options.split, segment=options.segment,
                    jobs=options.jobs)
                loaded_model = job["model"]
            separator.update_parameter(callback=lambda info: (
                send("progress", value=progress_of(info)) if info["state"] == "start" else None))

            stems = separator.separate_audio_file(Path(job["audio"]))[1]
            output = Path(job["output"])
            output.mkdir(parents=True, exist_ok=True)
            for name, source in stems.items():
                save_audio(source, str(output / f"{name}.wav"), samplerate=separator.samplerate,
                           clip=options.clip_mode, as_float=False, bits_per_sample=16)
            send("done")
        except (Exception, SystemExit):  # Demucs calls sys.exit() for some errors
            send("failed", error=traceback.format_exc())
        finally:
            stems = source = None  # do not keep the audio in memory until the next job


if __name__ == "__main__":
    main(float(sys.argv[1]))
