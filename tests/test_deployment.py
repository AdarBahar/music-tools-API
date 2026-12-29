"""The deployment files must not open data or services that skip the API key check."""

import re
import tomllib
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


def test_docker_ci_and_the_package_use_one_python_version():
    images = re.findall(r"^FROM python:(\S+)-slim", (ROOT / "Dockerfile").read_text(), re.M)
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    package = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert (ROOT / ".python-version").read_text().strip() == ci["env"]["PYTHON_VERSION"]
    assert set(images) == {ci["env"]["PYTHON_VERSION"]} == {package["requires-python"].removeprefix(">=")}


def test_docker_and_ci_use_one_uv_version():
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    assert f"astral-sh/uv:{ci['env']['UV_VERSION']} " in (ROOT / "Dockerfile").read_text()


def test_models_and_temporary_files_are_in_volumes():
    volumes = COMPOSE["services"]["music-tools-api"]["volumes"]
    assert {"model_cache:/home/app/.cache", "temp_data:/app/temp"} <= set(volumes)
    assert {"model_cache", "temp_data"} <= set(COMPOSE["volumes"])


def test_local_files_do_not_go_into_the_image():
    """An old environment such as .venv.old added 1.2 GB to the image."""
    ignored = (ROOT / ".dockerignore").read_text().splitlines()
    assert {".env", ".venv*/", "ssl/", "docker-compose*.yml"} <= set(ignored)
