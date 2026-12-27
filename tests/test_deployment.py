"""The deployment files must not open data or services that skip the API key check."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text())


def test_redis_and_api_ports_listen_on_localhost_by_default():
    assert COMPOSE["services"]["redis"]["ports"] == ["127.0.0.1:6380:6379"]
    assert COMPOSE["services"]["music-tools-api"]["ports"] == [
        "${API_BIND_ADDRESS:-127.0.0.1}:8001:8000"
    ]


def test_nginx_cannot_read_the_output_directory():
    volumes = COMPOSE["services"]["nginx"]["volumes"]
    assert not [v for v in volumes if "outputs" in v]
    config = (ROOT / "nginx.conf").read_text()
    assert "alias" not in config
    assert "/downloads/" not in config
