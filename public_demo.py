"""Public presentation instance. Run as one process, one game per browser tab."""
import json
import os
import re
from gzip import compress
from hashlib import sha256
from threading import Lock
from functools import lru_cache
from io import BytesIO
from time import monotonic
from pathlib import Path

import qrcode
from qrcode.image.pure import PyPNGImage
from waitress import serve

# Only a dedicated runtime key can enable the public agent. Never use a developer .env.
import play
from bots.llm import agent, openrouter
from bots.llm.diagnostics import log
agent.ENV_FILE = Path("/dev/null")
log.setLevel("ERROR")
os.environ["LLM_LOG_DIR"] = "off"
os.environ["LLM_EXPLAIN"] = "false"
os.environ["LLM_DECISION_RETRIES"] = "0"
os.environ["OPENROUTER_MAX_CALLS_PER_DECISION"] = "2"
os.environ["OPENROUTER_MAX_REQUESTS"] = "60"
os.environ.setdefault("OPENROUTER_TIMEOUT", "10")
if not os.environ.get("OPENROUTER_MODEL"):
    os.environ["OPENROUTER_MODEL"] = "deepseek/deepseek-v4.1-flash-1214"
    os.environ.setdefault("OPENROUTER_PROVIDER", "primalabs/mxfp4")
    os.environ.setdefault("OPENROUTER_MAX_TOKENS", "512")

# Bound the total number of requests, including tools and failed attempts.
# A separate capped key is still necessary because redeploys reset this counter.
count_lock = Lock()
remaining = int(os.getenv("DEMO_API_CALLS", "5000"))


def allow_call():
    global remaining
    with count_lock:
        if remaining <= 0:
            return False
        remaining -= 1
        return True


openrouter.request_allowed = allow_call
play.MAX_SESSIONS = 400
play.PUBLIC_DEMO = True
catalog = play.catalog()
catalog["guest"] = True
if not catalog["llm_available"] or remaining <= 0:
    catalog["llm_available"] = False
    del catalog["bots"]["llm"]
files = {path: (file.read_bytes(), mime) for path, (file, mime) in play.FILES.items() if file.is_file()}
files["/qr"] = ((play.ROOT / "qr.html").read_bytes(), "text/html; charset=utf-8")
# Новая сборка сразу подхватывается и в браузерах, где уже открывали игру.
if "/" in files:
    html, content_type = files["/"]
    for asset in ("/arena.js", "/arena.css", "/theme.css"):
        if asset in files:
            version = sha256(files[asset][0]).hexdigest()[:12]
            html = html.replace(f'"{asset}"'.encode(), f'"{asset}?v={version}"'.encode())
    files["/"] = (html, content_type)
packed = {path: compress(data) for path, (data, mime) in files.items()
          if mime.startswith("text/") or mime == "image/svg+xml"}

# A burst from one auditorium may come from a single Wi-Fi address.
# Allow 120 starts at once, replenish 3 per second for the whole instance.
credits, updated = 120., monotonic()


def admit():
    global credits, updated
    with play.sessions_lock:
        now = monotonic()
        credits = min(120, credits + (now - updated) * 3)
        updated = now
        if credits < 1:
            return False
        credits -= 1
        return True


@lru_cache(maxsize=4)
def qr(host):
    if not re.fullmatch(r"[a-zA-Z0-9.-]{1,200}(:[0-9]{1,5})?", host):
        raise ValueError
    local = host.split(":")[0] in ("localhost", "127.0.0.1")
    url = ("http://" if local else "https://") + host + "/"
    result = BytesIO()
    qrcode.make(url, image_factory=PyPNGImage, box_size=32, border=4).save(result)
    return result.getvalue()


def app(env, start_response):
    def send(data, mime="application/json; charset=utf-8", code="200 OK", zipped=False):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        headers = [("Content-Type", mime), ("Content-Length", str(len(data))),
                   ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                   ("X-Frame-Options", "SAMEORIGIN" if path == "/" else "DENY"), ("Referrer-Policy", "no-referrer")]
        if zipped:
            headers.extend([("Content-Encoding","gzip"), ("Vary","Accept-Encoding")])
        if path in files and path not in ("/", "/qr", "/video"):
            headers[2] = ("Cache-Control", "public, max-age=600")
        start_response(code, headers)
        return [] if env["REQUEST_METHOD"] == "HEAD" else [data]

    path = env["PATH_INFO"]
    method = env["REQUEST_METHOD"]
    try:
        if method in ("GET", "HEAD"):
            if path in files:
                if path in packed and "gzip" in env.get("HTTP_ACCEPT_ENCODING", ""):
                    return send(packed[path], files[path][1], zipped=True)
                return send(*files[path])
            if path == "/api/catalog":
                if remaining <= 0:
                    local = {key: name for key, name in catalog["bots"].items() if key != "llm"}
                    return send(dict(catalog, bots=local, llm_available=False))
                return send(catalog)
            if path == "/health":
                return send({"ok": "/" in files and "/arena.js" in files})
            if path == "/qr.png":
                return send(qr(env.get("HTTP_HOST", "")), "image/png")
        if method != "POST" or path not in ("/api/new", "/api/advance", "/api/action", "/api/resume"):
            return send({"error": "Недоступно в гостевом режиме."}, code="404 Not Found")
        if env.get("CONTENT_TYPE", "").split(";")[0] != "application/json":
            raise ValueError
        size = int(env.get("CONTENT_LENGTH") or "0")
        if not 0 < size <= 4096:
            raise ValueError
        body = json.loads(env["wsgi.input"].read(size))
        if not isinstance(body, dict):
            raise ValueError
        if path == "/api/new":
            bots = body.get("bots")
            if (not isinstance(bots, list) or not 1 <= len(bots) <= 3
                    or any(not isinstance(bot, str) or bot not in catalog["bots"] for bot in bots)
                    or bots.count("llm") > 1):
                raise ValueError
            if "llm" in bots and remaining <= 0:
                return send({"error": "Лимит ИИ исчерпан. Выберите другого бота."}, code="400 Bad Request")
            if not admit():
                return send({"error": "Много новых партий. Повторите через несколько секунд."},
                            code="429 Too Many Requests")
            return send(play.handle_web_api(path, body))

        token = body["game_id"]
        if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token):
            raise ValueError
        with play.sessions_lock:
            session = play.sessions.get(token)
        if session is None:
            return send({"error": "Партия завершена на сервере. Начните новую игру."}, code="410 Gone")
        if path == "/api/resume":
            with session.lock:
                return send(play.web_snapshot(play.table(session)))
        if type(body["version"]) is not int:
            raise ValueError
        if path == "/api/action" and not isinstance(body["action"], dict):
            raise ValueError
        return send(play.handle_web_api(path, body))
    except ValueError as exc:
        if str(exc) in ("Укажите разные имена игроков.", "Выберите бота из списка."):
            return send({"error": str(exc)}, code="400 Bad Request")
        return send({"error": "Проверьте выбранное действие и повторите ход."}, code="400 Bad Request")
    except (KeyError, TypeError, IndexError, AttributeError, RecursionError, OverflowError):
        return send({"error": "Проверьте выбранное действие и повторите ход."}, code="400 Bad Request")


if __name__ == "__main__":
    if not all(name in files for name in ("/", "/arena.js", "/arena.css", "/theme.css")):
        raise SystemExit("Сначала соберите интерфейс.")
    serve(app, host=os.getenv("BIND_HOST", "127.0.0.1"), port=int(os.getenv("PORT", "8080")),
          threads=36, connection_limit=512, max_request_body_size=4096, max_request_header_size=16384, channel_timeout=45, clear_untrusted_proxy_headers=True)
