"""The web page at /ui."""

import json
import re
from pathlib import Path

import main
from app.api.routes import stems, ui
from app.core.config import settings
from app.core.jobs import QueueFullError

ROOT = Path(__file__).resolve().parent.parent


def _settings(page: str) -> dict:
    return json.loads(re.search(r'<script type="application/json" id="settings">(.*?)</script>', page).group(1))


def test_the_page_needs_no_key_and_has_no_secret(client):
    response = client.get("/ui")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["cache-control"] == "no-store"
    for secret in ("test-key", "redis", str(settings.OUTPUT_DIR)):
        assert secret not in response.text


def test_the_page_shows_the_options_of_the_api(client):
    values = _settings(client.get("/ui").text)
    assert values["models"] == settings.supported_demucs_models_list
    assert values["audioFormats"] == settings.SUPPORTED_AUDIO_FORMATS
    assert values["stemFormats"] == settings.SUPPORTED_STEM_FORMATS
    assert values["extensions"] == settings.ALLOWED_AUDIO_EXTENSIONS
    assert values["maxFileMb"] == settings.MAX_FILE_SIZE_MB
    assert values["keyHeader"] == settings.API_KEY_HEADER


def test_only_the_script_of_the_page_can_run(client):
    pages = [client.get("/ui") for _ in range(2)]
    nonces = [re.search(r"script-src 'nonce-([\w-]+)'", page.headers["content-security-policy"]).group(1)
              for page in pages]
    assert nonces[0] != nonces[1]
    assert "{{" not in pages[0].text
    policy = pages[0].headers["content-security-policy"]
    assert "default-src 'none'" in policy and "unsafe" not in policy and "frame-ancestors 'none'" in policy
    scripts = re.findall(r"<script[^>]*>", pages[0].text)
    assert scripts == ['<script type="application/json" id="settings">', f'<script nonce="{nonces[0]}">']
    assert not re.search(r'\son\w+=|\sstyle="|src="http|innerHTML', pages[0].text)


def test_a_setting_cannot_end_the_script_element(monkeypatch):
    monkeypatch.setattr(settings, "API_KEY_HEADER", "</script><b>")
    assert "<" not in ui._page_settings()
    assert json.loads(ui._page_settings())["keyHeader"] == "</script><b>"


def test_the_page_calls_only_routes_that_exist(client):
    page = client.get("/ui").text
    paths = set(re.findall(r'"(/api/v1/[^"]*)"', page))
    assert paths == {"/api/v1/models", "/api/v1/youtube-to-mp3", "/api/v1/jobs/separate-stems"}
    assert paths <= set(main.app.openapi()["paths"])
    assert client.get("/").json()["endpoints"]["web_page"] == "/ui"


def test_the_api_accepts_a_local_file_from_the_page(client, auth, monkeypatch):
    # Chrome names an M4A file audio/x-m4a, and the API refuses that name. The page sends a neutral type.
    assert 'new Blob([song], { type: "application/octet-stream" })' in client.get("/ui").text
    m4a = b"\x00\x00\x00\x20ftypM4A " + bytes(5000)
    monkeypatch.setattr(stems.job_queue, "add", _refuse)
    answer = client.post("/api/v1/jobs/separate-stems", headers=auth,
                         files={"file": ("song.m4a", m4a, "application/octet-stream")})
    assert answer.status_code == 503, answer.text  # the file passed the checks and reached the queue


async def _refuse(run, on_end):
    on_end()
    raise QueueFullError()


def test_the_page_polls_slower_than_the_nginx_limit(client):
    rate = int(re.search(r"zone=api:\S+ rate=(\d+)r/m", (ROOT / "nginx.conf").read_text()).group(1))
    seconds = int(re.search(r"polls < 6 \? 5000 : (\d+)000", client.get("/ui").text).group(1))
    assert 60 / seconds < rate


def test_the_page_stops_old_work_and_keeps_its_controls(client):
    # The suite has no browser, so this test only makes sure that the four lines stay in the page.
    page = client.get("/ui").text
    key_form = page[page.index("function showKeyForm"):page.index('$("key-form").addEventListener')]
    assert '$("lanes").querySelectorAll("audio")) audio.pause()' in key_form
    failed = page[page.index('job.status === "failed"'):page.index("mixer.progress(job.progress)")]
    assert "song ? reason" in failed and "choose the file again" in failed
    save_all = page[page.index('$("save-all").addEventListener'):page.index("new ResizeObserver")]
    assert save_all.index("await pause") < save_all.index("if (current !== run) return")
    start = page[page.index("const first = run"):]
    assert start.index('$("change-key").hidden = !key') < start.index("persist(")
