"""
Checks that run before FastAPI reads the request body.

FastAPI parses the body before it runs the dependencies and before the slowapi
decorator. Without this route class, a client without a key can make the server
receive and store a full upload.
"""

from typing import Callable

from fastapi import HTTPException, Request
from fastapi.routing import APIRoute

from app.core.auth import verify_api_key
from app.core.config import settings
from app.core.rate_limit import check_limit

# Space for the multipart boundaries, the part headers and the form fields.
MULTIPART_OVERHEAD_BYTES = 1024 * 1024
JSON_BODY_LIMIT_BYTES = 64 * 1024


def upload_body_limit() -> int:
    """Largest body for a file upload. Follows MAX_FILE_SIZE_MB."""
    return settings.MAX_FILE_SIZE_BYTES + MULTIPART_OVERHEAD_BYTES


def json_body_limit() -> int:
    return JSON_BODY_LIMIT_BYTES


def _too_large(max_bytes: int) -> HTTPException:
    return HTTPException(
        status_code=413,
        detail=f"Request body too large. Maximum size: {max_bytes // 1024} KB",
        # The rest of the body is not read, so the connection cannot be used again.
        headers={"Connection": "close"},
    )


def _limited_receive(receive: Callable, max_bytes: int) -> Callable:
    """Count the bytes that arrive. A chunked body has no Content-Length."""
    received = 0

    async def limited():
        nonlocal received
        message = await receive()
        if message["type"] == "http.request":
            received += len(message.get("body", b""))
            if received > max_bytes:
                raise _too_large(max_bytes)
        return message

    return limited


def guarded_route(body_limit: Callable[[], int]) -> type[APIRoute]:
    """Return a route class that checks key, rate limit and size before the body.

    Use it only for a router where every route needs an API key.
    """

    class GuardedRoute(APIRoute):
        def get_route_handler(self) -> Callable:
            handler = super().get_route_handler()

            async def guarded(request: Request):
                await verify_api_key(request.headers.get(settings.API_KEY_HEADER))
                check_limit(request, self.endpoint)

                max_bytes = body_limit()
                length = request.headers.get("content-length", "")
                if length.isdecimal() and int(length) > max_bytes:
                    raise _too_large(max_bytes)

                receive = _limited_receive(request.receive, max_bytes)
                return await handler(Request(request.scope, receive, request._send))

            return guarded

    return GuardedRoute
