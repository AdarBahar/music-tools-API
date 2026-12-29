"""
HTTP middleware as pure ASGI classes.

They call the application directly. BaseHTTPMiddleware (@app.middleware) adds a
task and a stream to each request.
"""

import asyncio
import logging
import time
import uuid
from typing import Optional

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.auth import log_security_event
from app.core.config import settings
from app.core.metrics import record_request, update_memory_metrics
from app.core.request_id import HEADER as REQUEST_ID_HEADER
from app.core.request_id import SAFE_ID, request_id

logger = logging.getLogger(__name__)

# Extra seconds for a route whose service has its own time limit.
SERVICE_TIMEOUT_GRACE = 30


def request_timeout(path: str) -> int:
    """Return the time limit in seconds for a request path."""
    if "/separate-stems" in path:
        # The time limit of the service starts after the wait for a free slot.
        return (settings.STEM_SEPARATION_TIMEOUT + settings.OPERATION_WAIT_SECONDS
                + SERVICE_TIMEOUT_GRACE)
    if "/youtube-info" in path:
        return settings.YOUTUBE_DOWNLOAD_TIMEOUT
    if "/youtube-to-mp3" in path:
        # The service stops the job at the limit. Give it time to send its own 504.
        return settings.YOUTUBE_DOWNLOAD_TIMEOUT + SERVICE_TIMEOUT_GRACE
    if "/health" in path or "/api/v1/stats" in path:
        return 30  # Short timeout for health/info endpoints
    return settings.API_REQUEST_TIMEOUT


class TimeoutMiddleware:
    """Send a 504 when the response does not start in time.

    The limit ends when the response starts, so a long file download can complete.

    The application is not cancelled. A cancellation cannot stop a worker thread, but
    it releases the slot of a separation while Demucs still runs. Then a second
    Demucs process can start.
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope["path"]
        timeout = request_timeout(path)
        started = False
        timeout_response: Optional[asyncio.Task] = None

        async def send_in_time(message: Message) -> None:
            nonlocal started
            if timeout_response is not None:
                return  # the client already has the 504
            if message["type"] == "http.response.start":
                started = True
                timer.cancel()
            await send(message)

        def on_timeout() -> None:
            nonlocal timeout_response
            if started:
                return
            logger.warning(f"Request timeout ({timeout}s) for {scope['method']} {path}")
            response = JSONResponse(
                status_code=504,
                content={
                    "success": False,
                    "error": f"Request timeout after {timeout} seconds",
                    "timeout_seconds": timeout
                }
            )
            # The application can end much later. The task sends the 504 now.
            timeout_response = asyncio.create_task(response(scope, receive, send))

        timer = asyncio.get_running_loop().call_later(timeout, on_timeout)
        try:
            await self.app(scope, receive, send_in_time)
        except Exception:
            if timeout_response is None:
                raise
            logger.exception(f"Error after the timeout of {scope['method']} {path}")
        finally:
            timer.cancel()

        if timeout_response is not None:
            await timeout_response


def _metrics_endpoint(scope: Scope) -> str:
    """Return the route template (for example /download/{file_id}).

    The raw path has an ID in it. A label with an ID creates a new series
    for each request, so memory use grows without limit.
    """
    path = getattr(scope.get("route"), "path", None)
    return path if path else "unmatched"


class ObservabilityMiddleware:
    """Collect request metrics and log security events and bad requests."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        start_time = time.perf_counter()
        request = Request(scope)
        started = False

        # Refresh memory metrics. The function limits how often it does real work.
        update_memory_metrics()

        def record(status_code: int) -> None:
            record_request(request.method, _metrics_endpoint(scope), status_code,
                           time.perf_counter() - start_time)

        async def observed_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                record(message["status"])
                await self._log_response(request, message["status"])
            await send(message)

        try:
            await self.app(scope, receive, observed_send)
        except Exception as e:
            if not started:
                record(500)
            await log_security_event(
                request,
                "request_error",
                {"endpoint": str(request.url), "error": str(e)}
            )
            raise

    @staticmethod
    async def _log_response(request: Request, status_code: int) -> None:
        if status_code == 401:
            await log_security_event(
                request,
                "authentication_failure",
                {"endpoint": str(request.url), "method": request.method}
            )

        # Extra context for 400/422 on stem uploads. Narrow on purpose, to avoid noisy logs.
        path = request.url.path
        if path.startswith("/api/v1/") and path.endswith("/separate-stems") and status_code in (400, 422):
            headers = request.headers
            logging.getLogger("uvicorn.error").warning(
                "Bad request to %s %s (status=%s, http=%s, ct=%s, cl=%s, te=%s, origin=%s, ua=%s, xff=%s)",
                request.method,
                path,
                status_code,
                request.scope.get("http_version"),
                headers.get("content-type"),
                headers.get("content-length"),
                headers.get("transfer-encoding"),
                headers.get("origin"),
                headers.get("user-agent"),
                headers.get("x-forwarded-for"),
            )


class RequestIDMiddleware:
    """Use the X-Request-ID of the client, or make one. Add it to the response."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        value = Headers(scope=scope).get(REQUEST_ID_HEADER, "")
        if not SAFE_ID.fullmatch(value):
            value = uuid.uuid4().hex
        # Starlette sends the 500 for an unhandled error outside this class.
        scope["request_id"] = value
        # No reset: Uvicorn logs an unhandled error after this call, in the same task.
        # Each request has its own task, so the value does not go to a different request.
        request_id.set(value)

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = value
            await send(message)

        await self.app(scope, receive, send_with_id)
