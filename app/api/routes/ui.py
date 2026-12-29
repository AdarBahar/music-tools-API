"""The web page at /ui. It uses the API routes in the browser, with the API key of the user."""

import json
import secrets
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.core.config import settings
from app.core.rate_limit import limit
from app.services.stem_service import DEMUCS_STEMS

router = APIRouter()
_PAGE = (Path(__file__).resolve().parents[2] / "ui" / "index.html").read_text(encoding="utf-8")


def _page_settings() -> str:
    """The options that the page shows. Anyone can read them, so do not add a secret."""
    values = {
        "keyHeader": settings.API_KEY_HEADER,
        "maxFileMb": settings.MAX_FILE_SIZE_MB,
        "extensions": settings.ALLOWED_AUDIO_EXTENSIONS,
        "audioFormats": settings.SUPPORTED_AUDIO_FORMATS,
        "audioFormat": settings.DEFAULT_AUDIO_FORMAT,
        "models": settings.supported_demucs_models_list,
        "model": settings.DEFAULT_DEMUCS_MODEL,
        "stemFormats": settings.SUPPORTED_STEM_FORMATS,
        "stemFormat": settings.DEFAULT_STEM_FORMAT,
        "stems": list(DEMUCS_STEMS),
        "retentionHours": settings.FILE_RETENTION_HOURS,
    }
    return json.dumps(values).replace("<", "\\u003c")  # "</script>" must not end the element


@router.get("/ui", include_in_schema=False)
@limit(settings.RATE_LIMIT_INFO_OPERATIONS)
async def web_page(request: Request) -> HTMLResponse:
    """The page needs no key. Each API request from the page does."""
    nonce = secrets.token_urlsafe(16)
    page = _PAGE.replace("{{nonce}}", nonce).replace("{{settings}}", _page_settings())
    return HTMLResponse(page, headers={
        # The page has the API key, so it runs only its own script and calls only this server.
        "Content-Security-Policy": (
            f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; img-src data:; "
            "connect-src 'self' blob:; media-src blob:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        ),
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    })
