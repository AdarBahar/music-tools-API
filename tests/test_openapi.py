"""The OpenAPI schema and openapi.json agree with the application."""

import subprocess
import sys
from pathlib import Path

import pytest

import main
from app.api.routes import downloads, stems, youtube
from app.core.config import settings
from app.core.rate_limit import limiter
from app.models import responses
from app.models.requests import YouTubeToMP3Request

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = main.app.openapi()
OPERATIONS = {(method, path): operation for path, item in SCHEMA["paths"].items()
              for method, operation in item.items()}
NO_KEY = {("get", "/"): None, ("get", "/health"): [{}, {"ApiKey": []}]}  # /health shows more with a key


def test_openapi_json_is_up_to_date(tmp_path):
    new = tmp_path / "openapi.json"
    subprocess.run([sys.executable, str(ROOT / "scripts" / "export_openapi.py"), str(new)], check=True)
    same = new.read_text() == (ROOT / "openapi.json").read_text()  # pytest prints no diff of 3000 lines
    assert same, "Run: python scripts/export_openapi.py"


def test_the_key_is_a_security_scheme():
    scheme = SCHEMA["components"]["securitySchemes"]["ApiKey"]
    assert (scheme["type"], scheme["in"], scheme["name"]) == ("apiKey", "header", settings.API_KEY_HEADER)
    for key, operation in OPERATIONS.items():
        assert operation.get("security") == NO_KEY.get(key, [{"ApiKey": []}]), key
        assert ("401" in operation["responses"]) is (key not in NO_KEY), key


def test_routes_with_a_limit_list_the_429():
    routes = [("", route) for route in main.app.routes if ("get", getattr(route, "path", None)) in OPERATIONS]
    routes += [("/api/v1", route) for module in (youtube, stems, downloads) for route in module.router.routes]
    checked = set()
    for prefix, route in routes:
        for method in route.methods:
            key = (method.lower(), prefix + route.path)
            name = f"{route.endpoint.__module__}.{route.endpoint.__name__}"
            assert ("429" in OPERATIONS[key]["responses"]) is (name in limiter._route_limits), key
            checked.add(key)
    assert checked == set(OPERATIONS)


def test_each_response_has_the_504_the_request_id_and_a_body():
    for key, operation in OPERATIONS.items():
        assert "504" in operation["responses"], key
        for status, response in operation["responses"].items():
            assert "X-Request-ID" in response["headers"], (key, status)
            assert all(content["schema"] for content in response["content"].values()), (key, status)


@pytest.mark.parametrize("path,status,body,model", [
    ("youtube-to-mp3", "422", {"success": False, "error": "x"}, "YouTubeToMP3Response"),
    ("youtube-to-mp3", "422", {"detail": []}, "HTTPValidationError"),
    ("youtube-to-mp3", "504", {"success": False, "error": "x"}, "YouTubeToMP3Response"),
    ("youtube-to-mp3", "504", {"success": False, "error": "x", "timeout_seconds": 1}, "RequestTimeoutError"),
    ("separate-stems", "503", {"success": False, "error": "x"}, "StemSeparationResponse"),
    ("separate-stems", "503", {"detail": "x"}, "ErrorDetail"),
    ("separate-stems", "504", {"success": False, "error": "x"}, "StemSeparationResponse"),
    ("separate-stems", "504", {"success": False, "error": "x", "timeout_seconds": 1}, "RequestTimeoutError"),
])
def test_the_first_model_that_fits_is_the_correct_one(path, status, body, model):
    content = OPERATIONS["post", f"/api/v1/{path}"]["responses"][status]["content"]
    names = [option["$ref"].rsplit("/", 1)[1] for option in content["application/json"]["schema"]["anyOf"]]
    schemas = SCHEMA["components"]["schemas"]
    assert next(n for n in names if set(schemas[n].get("required", ())) <= set(body)) == model


def test_files_and_metrics_are_not_json():
    def types(path):
        return list(OPERATIONS["get", path]["responses"]["200"]["content"])

    assert types("/api/v1/download/{file_id}") == ["audio/*"]
    assert types("/api/v1/download/{job_id}/{filename}") == ["audio/*"]
    assert types("/metrics") == ["text/plain"]
    for operation in OPERATIONS.values():
        assert list(operation["responses"]["504"]["content"]) == ["application/json"]


@pytest.mark.parametrize("method,path,model", [
    ("get", "/", responses.ServiceInfo),
    ("get", "/health", responses.HealthResponse),
    ("get", "/api/v1/models", responses.ModelsResponse),
    ("get", "/api/v1/formats", responses.FormatsResponse),
    ("post", "/api/v1/cleanup", responses.CleanupResponse),
    ("get", "/api/v1/youtube-info", responses.VideoInfoResponse),
])
def test_a_real_response_has_exactly_the_fields_of_its_model(client, auth, monkeypatch, method, path, model):
    import yt_dlp
    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", lambda *args, **kwargs: {
        "title": "Song", "duration": 3, "formats": [
            {"format_id": "140", "ext": "m4a", "acodec": "aac", "vcodec": "none", "abr": 129.5, "asr": 44100}]})
    params = {"url": "https://youtu.be/abc"} if path.endswith("youtube-info") else None
    body = client.request(method, path, headers=auth, params=params).json()
    # An extra field fails here, but not in the checks of /health. "timestamp" can have a different text form.
    parsed = model.model_validate(body).model_dump(exclude_unset=True)
    if path == "/health":
        body.pop("timestamp"), parsed.pop("timestamp")
    assert parsed == body


def test_the_documented_error_bodies(client, auth):
    unauthorized = client.get("/api/v1/models")
    assert unauthorized.status_code == 401
    responses.ErrorDetail.model_validate(unauthorized.json())
    for _ in range(100):
        limited = client.get("/api/v1/models", headers=auth)
        if limited.status_code == 429:
            break
    assert limited.status_code == 429
    responses.RateLimitError.model_validate(limited.json())


def test_the_schema_shows_the_options_that_the_api_accepts():
    schemas = SCHEMA["components"]["schemas"]
    assert schemas["YouTubeToMP3Request"]["properties"]["audio_format"]["enum"] == settings.SUPPORTED_AUDIO_FORMATS
    forms = [schema["properties"] for name, schema in schemas.items() if name.startswith("Body_")]
    assert len(forms) == 2
    for form in forms:
        assert form["model"]["enum"] == settings.supported_demucs_models_list
        assert form["output_format"]["enum"] == settings.SUPPORTED_STEM_FORMATS
        # Without an example, the Swagger UI sends the word "string" and the API returns HTTP 400.
        assert form["stems"]["example"] == ""


def test_each_parameter_has_a_description():
    fields = {f"{key} {p['name']}": p for key, o in OPERATIONS.items() for p in o.get("parameters", ())}
    for name, schema in SCHEMA["components"]["schemas"].items():
        if name.startswith("Body_") or name == "YouTubeToMP3Request":
            fields.update({f"{name} {field}": value for field, value in schema["properties"].items()})
    assert len(fields) >= 18
    assert [name for name, field in fields.items() if not field.get("description")] == []


def test_the_example_requests_are_valid():
    body = OPERATIONS["post", "/api/v1/youtube-to-mp3"]["requestBody"]["content"]["application/json"]
    assert len(body["examples"]) == 5
    for example in body["examples"].values():
        YouTubeToMP3Request.model_validate(example["value"])


def test_no_description_is_shown_as_code():
    texts = {"app": SCHEMA["info"]["description"]} | {key: o["description"] for key, o in OPERATIONS.items()}
    assert [key for key, text in texts.items() if "\n    " in text or text.startswith(" ")] == []
