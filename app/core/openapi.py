"""
Parts of the OpenAPI schema that FastAPI cannot read from the code.

Nothing here changes a response. FastAPI knows only the success model and the
422 of a route, so the other status codes are listed in the route decorators.
"""

from typing import Any, Callable

from fastapi import FastAPI

from app.core.request_id import HEADER as REQUEST_ID_HEADER
from app.models.responses import ErrorDetail, RateLimitError, RequestTimeoutError

_ERRORS: dict[int, dict[str, Any]] = {
    400: {"model": ErrorDetail, "description": "Invalid request"},
    401: {"model": ErrorDetail, "description": "The API key is missing or invalid"},
    404: {"model": ErrorDetail, "description": "Not found"},
    413: {"model": ErrorDetail, "description": "The request body is too large"},
    429: {"model": RateLimitError, "description": "Rate limit exceeded"},
    500: {"model": ErrorDetail, "description": "Internal server error"},
    504: {"model": RequestTimeoutError, "description": "The request took too long"},
    507: {"model": ErrorDetail, "description": "The server has too little free disk space"},
}

AUDIO_FILE: dict[int, dict[str, Any]] = {
    200: {
        "description": "The audio file",
        "content": {"audio/*": {"schema": {"type": "string", "format": "binary"}}},
    }
}

METRICS_TEXT: dict[int, dict[str, Any]] = {
    200: {
        "description": "The metrics in the text format of Prometheus",
        "content": {"text/plain": {"schema": {"type": "string"}}},
    }
}

RETRY_AFTER = {
    "Retry-After": {
        "description": "Seconds to wait before the next try. Not in each 503.",
        "schema": {"type": "integer"},
    }
}


def errors(*status_codes: int) -> dict[int, dict[str, Any]]:
    """Return the `responses` of a route. Each route can also return the 504."""
    return {code: dict(_ERRORS[code]) for code in (*status_codes, 504)}


def with_request_id(build: Callable[[], dict]) -> Callable[[], dict]:
    """Add the X-Request-ID header to each response in the schema."""
    def openapi() -> dict:
        schema = build()
        schema["components"].setdefault("headers", {})["RequestID"] = {
            "description": "The ID of the request. The log lines of the server show the same ID.",
            "schema": {"type": "string"},
        }
        for path in schema["paths"].values():
            for operation in path.values():
                for response in operation["responses"].values():
                    response.setdefault("headers", {})[REQUEST_ID_HEADER] = {
                        "$ref": "#/components/headers/RequestID"
                    }
        return schema

    return openapi


def document_request_id(app: FastAPI) -> None:
    app.openapi = with_request_id(app.openapi)
