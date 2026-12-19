"""Локальный сервер игры. Первый запуск и сборка интерфейса описаны в README.md."""
import argparse
import json
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from bots.bots import BOTS, bot_step, make_bot
from bots.base import Player

from engine import AREAS, BOARD, BOARD_SIZE, CHANCE_CARDS, CHEST_CARDS, ROUND_LIMIT, START_CASH, Game

ROOT = Path(__file__).parent.resolve()
WEB = ROOT / "web"
PUBLIC = ROOT / "frontend/public"
BUILD_HINT = (
    "API работает. Чтобы собрать интерфейс, откройте второй терминал в папке проекта и выполните команды по очереди.\n\n"
    "cd frontend\npnpm install --frozen-lockfile\npnpm build\n\nЗатем обновите страницу."
)
FILES = {
    "/": (WEB / "index.html", "text/html; charset=utf-8"),
    "/arena.js": (WEB / "arena.js", "text/javascript"),
    "/arena.css": (WEB / "arena.css", "text/css"),
    "/theme.css": (PUBLIC / "theme.css", "text/css"),
    "/town.svg": (PUBLIC / "town.svg", "image/svg+xml"),
    "/moscow-day.svg": (PUBLIC / "moscow-day.svg", "image/svg+xml"),
    "/landmarks.webp": (PUBLIC / "landmarks.webp", "image/webp"),
}


def catalog():
    """В браузер отправляем имена ботов. Сами функции работают в Python."""
    return {
        "board": [dict(asdict(tile), interest=tile.interest) for tile in BOARD],
        "AREAS": AREAS, "board_size": BOARD_SIZE, "cap": ROUND_LIMIT, "initial": START_CASH,
        "bots": {code: bot["name"] for code, bot in BOTS.items()},
        "cards": {"chance": CHANCE_CARDS, "chest": CHEST_CARDS},
    }


def table(game):
    """Снимок игры и данные для отрисовки кнопок, цен и балансов."""
    state = vars(game).copy()
    state["players"] = [asdict(p) for p in game.players]
    state["view"] = {
        "stock": game.stock(), "actor": game.actor.id, "actions": game.actions(),
        "bank": game.bank_options(),
        "sell": game.own_sale_lots(game.actor),
        "build": game.developable(game.actor), "sale": game.sale_lots(game.actor),
        "rent": [game.rent(i) for i in range(len(BOARD))],
        "worth": [game.worth(p) for p in game.players],
    }
    return state


def restore(state):
    """Перед каждым действием собираем объект Game из снимка браузера."""
    for player in state["players"]:
        game.players
    players = [
        {k: v for k, v in p.items() if k != "id"} for p in state["players"]
    ]
    players = [
        Player(id=i, **profile) if profile["kind"] == "human" else BOTS[profile["style"]]["bot_class"](id=i, **profile) for i, profile in enumerate(roster)]
    game = Game(players, state["seed"])
    game.mortgaged = state.get("mortgaged", game.mortgaged)
    game.debts = state.get("debts", [])
    for key in ("rng", "owners", "levels", "active", "round", "phase", "built",
                "traded", "doubles", "dice", "last_move", "auction", "trade", "events",
                "last_card", "winner_ids", "end_type"):
        setattr(game, key, state[key])
    return game


def handle_api(path, body):
    if path == "/api/new":
        code = body["bot"]
        if code not in BOTS:
            raise ValueError("Выберите бота из списка.")
        count = body.get("opponents", 1)
        if type(count) is not int or not 1 <= count <= 3:
            raise ValueError("Выберите от одного до трёх соперников.")
        roster = [{"name": "Вы", "kind": "human"}]
        for name in ("Лев", "София", "Марк")[:count]:
            roster.append({"name": name if count > 1 else BOTS[code]["name"],
                           "kind": "bot", "style": code, "bot_params": body.get("bot_params", {})})
        game = Game(roster, body["seed"])
        return table(game)

    if path not in ("/api/action", "/api/advance"):
        raise ValueError("Неизвестный запрос.")

    game = restore(body["state"])
    if path == "/api/advance":
        bot_step(game)
    elif game.actor.kind != "human" or not game.apply(body["action"]):
        raise ValueError("Недопустимый ход.")
    return table(game)


class Handler(BaseHTTPRequestHandler):
    def send_body(self, status, content_type, payload):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def send_json(self, status, value):
        self.send_body(status, "application/json", json.dumps(value).encode())

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/api/catalog":
            self.send_json(200, catalog())
        elif path in FILES:
            file, mime = FILES[path]
            if file.is_file():
                self.send_body(200, mime, file.read_bytes())
            elif file.parent == WEB:
                self.send_body(503, "text/plain; charset=utf-8", BUILD_HINT.encode())
            else:
                self.send_error(404)
        else:
            self.send_error(404)

    def do_POST(self):
        try:
            if self.headers.get_content_type() != "application/json":
                raise ValueError("Требуется JSON.")
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 1024 * 1024:
                raise ValueError("Неверный размер запроса.")
            body = json.loads(self.rfile.read(size))
            result = handle_api(urlsplit(self.path).path, body)
        except (ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
            self.send_json(400, {"error": str(error)})
            return
        self.send_json(200, result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=18746)
    port = parser.parse_args().port
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        if not (WEB / "index.html").is_file():
            print(BUILD_HINT, flush=True)
        print(f"Открой http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass

