"""Локальный сервер игры. Первый запуск и сборка интерфейса описаны в README.md."""
import argparse
import json
from collections import OrderedDict
from copy import deepcopy
from dataclasses import asdict, dataclass, field, fields
from threading import Lock
from time import strftime
from uuid import uuid4
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from bots.bots import BOTS, BotConfig, bot_step, prepare_bots
from bots.llm.llm_bot import LLMBot
from game_stats import announce_end, llm_stats
from logs import EndLog
from tournament import run_tournament, standings
from engine import AREAS, BOARD, BOARD_SIZE, CHANCE_CARDS, CHEST_CARDS, ROUND_LIMIT, START_CASH, TRADE_LIMIT, Game, Player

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
    "/material-symbols.css": (PUBLIC / "material-symbols.css", "text/css"),
    "/material-symbols.woff2": (PUBLIC / "material-symbols.woff2", "font/woff2"),
    "/snowflakes.png": (PUBLIC / "snowflakes.png", "image/png"),
    "/fireworks.png": (PUBLIC / "fireworks.png", "image/png"),
    "/crackle01.wav": (PUBLIC / "crackle01.wav", "audio/wav"),
    "/dice.svg": (PUBLIC / "dice.svg", "image/svg+xml"),
    "/dice.png": (PUBLIC / "dice.png", "image/png"),
    "/hat.png": (PUBLIC / "hat.png", "image/png"),
}


def catalog():
    """В браузер отправляем имена ботов. Сами функции работают в Python."""
    return {
        "board": [dict(asdict(tile), interest=tile.interest) for tile in BOARD],
        "AREAS": AREAS, "board_size": BOARD_SIZE, "cap": ROUND_LIMIT, "initial": START_CASH,
        "trade_limit": TRADE_LIMIT,
        "bots": {code: bot["name"] for code, bot in BOTS.items()},
        "cards": {"chance": CHANCE_CARDS, "chest": CHEST_CARDS},
    }


@dataclass
class GameSession:
    game: Game
    id: str = field(default_factory=lambda: uuid4().hex)
    version: int = 0
    lock: Lock = field(default_factory=Lock)
    llm_diagnostic: dict | None = None


# Локальный сервер хранит последние 100 партий. Турниры в этот список не попадают.
sessions = OrderedDict()
sessions_lock = Lock()
MAX_SESSIONS = 100


def table(session):
    """Только публичные данные. Состояние генераторов и память ботов остаются здесь."""
    game = session.game
    public_fields = (
        "seed", "owners", "mortgaged", "debts", "levels", "active", "round",
        "phase", "built", "trade_count", "doubles", "dice", "last_move", "auction",
        "trade", "events", "last_card", "winner_ids", "end_type",
    )
    state = {key: deepcopy(getattr(game, key)) for key in public_fields}
    state["game_id"] = session.id
    state["version"] = session.version
    state["players"] = [
        {key.name: deepcopy(getattr(player, key.name)) for key in fields(Player)}
        for player in game.players
    ]
    for player in game.players:
        stats = llm_stats(game, player)
        if stats is not None:
            state["players"][player.id]["llm"] = stats
    if session.llm_diagnostic:
        state["llm"] = session.llm_diagnostic.copy()
    state["view"] = {
        "stock": game.stock(), "actor": game.actor.id, "actions": game.actions(),
        "bank": game.bank_options(),
        "sell": game.own_sale_lots(game.actor),
        "build": game.developable(game.actor), "sale": game.sale_lots(game.actor),
        "rent": [game.rent(i) for i in range(len(BOARD))],
        "worth": [game.worth(p) for p in game.players],
    }
    return state


def new_session(body):
    # Форма может выбрать стратегию для каждого места или одну сразу для всех.
    if "bots" in body:
        codes = body["bots"]
    else:
        count = body.get("opponents", 1)
        if type(count) is not int or not 1 <= count <= 3:
            raise ValueError("Выберите от одного до трёх соперников.")
        codes = [body.get("bot")] * count
    if not isinstance(codes, list) or not 1 <= len(codes) <= 3:
        raise ValueError("Выберите от одного до трёх соперников.")

    options = body.get("llm_options", [None] * len(codes))
    if not isinstance(options, list) or len(options) != len(codes):
        raise ValueError("Проверьте число настроек ИИ для выбранных соперников.")
    names = body.get("player_names") or []
    if (not isinstance(names, list) or len(names) > 4
            or any(n is not None and not isinstance(n, str) for n in names)):
        raise ValueError("Проверьте имена игроков.")

    def player_name(seat):
        raw = names[seat] if seat < len(names) else None
        name = raw.strip() if isinstance(raw, str) else ""
        if len(name) > 24:
            raise ValueError("Имя игрока не должно превышать 24 символа.")
        return name

    players = [Player(id=0, name=player_name(0) or "Вы")]

    for seat, code in enumerate(codes, start=1):
        if not isinstance(code, str) or code not in BOTS:
            raise ValueError("Выберите бота из списка.")
        custom_name = player_name(seat)
        name = custom_name or BOTS[code]["name"]
        if not custom_name and codes.count(code) > 1:
            name += f" {codes[:seat].count(code)}"
        params = body.get("bot_params", {})
        agent_options = options[seat - 1]
        if code == "llm" and agent_options is not None:
            if (not isinstance(params, dict) or not isinstance(agent_options, dict)
                    or agent_options.keys() - {"memory_mode", "style"}):
                raise ValueError("Проверьте параметры ИИ.")
            params = {**params, **agent_options}
        bot = BotConfig(name, code, params)
        players.append(bot.create(seat, body["seed"]))
    game = Game(players, seed=body["seed"])

    def log_event(entry):
        if isinstance(entry, EndLog):
            announce_end(game, entry)
        elif entry.category == "move":
            print(f"{strftime('%H:%M:%S')} [MOVE] Раунд {game.round} · игрок {entry.player.id} · {entry}",
                  flush=True)

    game.logger = log_event
    prepare_bots(game)
    return GameSession(game)


def handle_api(path, body):
    if path == "/api/tournament":
        count = body["round_count"]
        if type(count) is not int or not 1 <= count <= 100:
            raise ValueError("В браузере можно запустить от 1 до 100 партий.")
        config = {"round_count": count, "seed_start": body["seed_start"], "bots": body["bots"],
                  "workers": body.get("workers", 1)}
        return standings(run_tournament(config))

    if path == "/api/new":
        session = new_session(body)
        with sessions_lock:
            sessions[session.id] = session
            if len(sessions) > MAX_SESSIONS:
                sessions.popitem(last=False)
        return table(session)
    if path not in ("/api/action", "/api/advance"):
        raise ValueError("Неизвестный запрос.")

    with sessions_lock:
        session = sessions.get(body["game_id"])
        if session is None:
            raise ValueError("Партия больше не хранится на сервере. Начните новую игру.")
        sessions.move_to_end(session.id)

    # Ожидание ответа модели блокирует ходы только в этой партии.
    with session.lock:
        if body["version"] != session.version:
            # При повторе запроса вернём актуальный снимок без второго действия.
            return table(session)

        game = session.game
        diagnostic = None
        if path == "/api/advance":
            actor = game.actor
            action = bot_step(game)
            strategy = actor.strategy
            if isinstance(strategy, LLMBot) and strategy.last_diagnostic:
                # В журнале остаются потолок, план, варианты цен и результаты расчётов.
                public = ("player", "round", "phase", "requests", "requests_used", "ms",
                          "tool_calls", "model", "provider", "cost")
                diagnostic = {k: strategy.last_diagnostic[k] for k in public
                              if k in strategy.last_diagnostic}
                diagnostic["action"] = action["type"]
        elif game.actor.kind != "human" or not game.apply(body["action"]):
            raise ValueError("Недопустимый ход.")
        session.llm_diagnostic = diagnostic
        session.version += 1
        return table(session)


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
