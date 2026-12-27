"""Exception text with server paths stays in the log."""

from pathlib import Path

import prometheus_client

from app.core import cleanup

SECRET = "/srv/secret/x"


def _fail(*args, **kwargs):
    raise OSError(SECRET)


def test_cleanup_error_hides_the_path(client, auth, monkeypatch):
    monkeypatch.setattr(cleanup, "cleanup_old_files", _fail)
    r = client.post("/api/v1/cleanup", headers=auth)
    assert r.json()["details"]["outputs"]["status"] == "error"
    assert SECRET not in r.text


def test_stats_error_hides_the_path(client, auth, monkeypatch):
    monkeypatch.setattr(Path, "rglob", _fail)
    r = client.get("/api/v1/stats", headers=auth)
    assert "error" in r.json()["directories"]["outputs"]
    assert SECRET not in r.text


def test_metrics_error_hides_the_path(client, auth, monkeypatch):
    monkeypatch.setattr(prometheus_client, "generate_latest", _fail)
    r = client.get("/metrics", headers=auth)
    assert "Error generating metrics" in r.text
    assert SECRET not in r.text
