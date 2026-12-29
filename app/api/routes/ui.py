"""The web page at /ui and the stem player at /player/.

The page uses the API routes in the browser, with the API key of the user."""

import json
import secrets
from pathlib import Path

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.core.config import settings
from app.core.rate_limit import limit
from app.services.stem_service import DEMUCS_STEMS

router = APIRouter()
_FOLDER = Path(__file__).resolve().parents[2] / "ui"
_PAGE = (_FOLDER / "index.html").read_text(encoding="utf-8")
# The Docker build puts sync-stem-player here. Without it, the page shows one simple player for each stem.
PLAYER = _FOLDER / "player"


class PlayerFiles(StaticFiles):
    """The files of the stem player. They have no secret and need no key."""

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        response.headers.update({
            # Only the files of the player: this also stops its analytics script. The sandbox is here
            # and not only in /ui, so a player in its own tab also cannot read the API key.
            "Content-Security-Policy": (
                "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                "media-src 'self' blob:; base-uri 'none'; form-action 'none'; frame-ancestors 'self'; "
                "sandbox allow-scripts"
            ),
            # The sandbox gives the player the origin "null", and a module script needs CORS.
            "Access-Control-Allow-Origin": "*",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-cache",
        })
        return response


def mount_player(app: FastAPI) -> None:
    if (PLAYER / "index.html").is_file():
        app.mount("/player", PlayerFiles(directory=PLAYER, html=True), name="player")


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
        "player": (PLAYER / "index.html").is_file(),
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
            "connect-src 'self' blob:; media-src blob:; frame-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        ),
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    })
