#!/usr/bin/env python3
"""Write openapi.json. Run it after a change to a route or a model.

    python scripts/export_openapi.py
"""

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def build() -> str:
    """Return the schema for the default settings, not for the settings of this computer."""
    os.environ.clear()
    os.chdir(Path(__file__).resolve().parent)  # the settings read .env in the current directory
    os.environ["LOG_LEVEL"] = "ERROR"
    sys.path.insert(0, str(ROOT))
    from main import app
    return json.dumps(app.openapi(), indent=2, ensure_ascii=False) + "\n"


if __name__ == "__main__":
    target = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "openapi.json"
    target.write_text(build(), encoding="utf-8")
