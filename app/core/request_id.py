"""An ID for each request, in the log lines and in a response header."""

import logging
import re
import uuid
from contextvars import ContextVar

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

HEADER = "X-Request-ID"
NO_REQUEST = "-"

# A client value goes into the log, so only safe characters are permitted.
_SAFE_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
# asyncio.to_thread and the Starlette thread pool copy this value into the worker thread.
request_id: ContextVar[str] = ContextVar("request_id", default=NO_REQUEST)


class RequestIDMiddleware:
    """Use the X-Request-ID of the client, or make one. Add it to the response."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        value = Headers(scope=scope).get(HEADER, "")
        if not _SAFE_ID.fullmatch(value):
            value = uuid.uuid4().hex
        # Starlette sends the 500 for an unhandled error outside this class.
        scope["request_id"] = value
        token = request_id.set(value)

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[HEADER] = value
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            request_id.reset(token)


def add_request_id_to_logs() -> None:
    """Give each log record a request_id, and show it in the lines of Uvicorn."""
    previous = logging.getLogRecordFactory()
    if not getattr(previous, "adds_request_id", False):
        def factory(*args, **kwargs):
            record = previous(*args, **kwargs)
            record.request_id = request_id.get()
            return record

        factory.adds_request_id = True
        logging.setLogRecordFactory(factory)

    # Uvicorn sets its log format before it imports the application.
    for name in ("uvicorn", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            style = getattr(handler.formatter, "_style", None)
            if style and "%(request_id)s" not in style._fmt:
                style._fmt = f"{style._fmt} [%(request_id)s]"
                handler.formatter._fmt = style._fmt
