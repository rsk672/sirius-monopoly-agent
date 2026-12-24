"""Турнир без браузера. Пример: python3 tournament.py tournament.toml."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import csv
from dataclasses import asdict, dataclass, fields
import multiprocessing
from pathlib import Path
import random
import sys
import time
import tomllib

from analytics import ActionMetrics, GameAnalytics, ratio
from bots.bots import BotConfig, bot_step, prepare_bots
from charts import build_charts
from csv_writer import write_csv
from engine import Game, UINT32
from game_stats import announce_end, llm_stats, outcome
from logs import EndLog


LLM_COUNTERS = ("requests", "errors", "model_decisions", "local_decisions",
                "tool_calls", "fallback_count", "budget_exhaustions")


@dataclass
class BotStats:
    name: str
    seat: int
    outcome: str
    place: int
    cash: int
    capital: int
    action_count: int
    bankruptcy_reason: str | None
    # Новые метрики действий. Старые поля выше не меняются.
    turns_played: int = 0
    jail_turns: int = 0
    buy_opportunities: int = 0
    buys: int = 0
    auctions_with_bid: int = 0
    auctions_won: int = 0
    trade_attempts: int = 0
    trade_successes: int = 0
    build_actions: int = 0
    rent_received: int = 0
    rent_paid: int = 0
    price_ratio_sum: float = 0.0
    price_ratio_count: int = 0
    auctions_total: int = 0
    llm_requests: int | None = None
    llm_errors: int | None = None
    llm_result: str | None = None
    llm_model_decisions: int | None = None
    llm_local_decisions: int | None = None
    llm_tool_calls: int | None = None
    llm_fallback_count: int | None = None
    llm_budget_exhaustions: int | None = None


@dataclass
class GameStats:
    game_id: int
    seed: int
    rounds: int
    end_type: str
    bots: list[BotStats]


def results(game, game_id, actions, analytics=None):
    """Порядок игроков не меняется. Номер места вычисляем отдельно."""
    capital = [game.worth(p) for p in game.players]
    eliminated = list(game.bankruptcies)
    rows = []
    for p in game.players:
        if p.out:
            place = len(game.players) - eliminated.index(p.id)
        else:
            place = 1 + sum(not q.out and capital[q.id] > capital[p.id] for q in game.players)
        metrics = analytics.players[p.id] if analytics else ActionMetrics()
        stats = llm_stats(game, p) or {}
        rows.append(BotStats(p.name, p.id, outcome(game, p), place, p.cash, capital[p.id],
                             actions[p.id], game.bankruptcies.get(p.id), **asdict(metrics),
                             llm_result=stats.get("result"),
                             **{"llm_" + key: stats.get(key) for key in LLM_COUNTERS}))
    return GameStats(game_id, game.seed, game.round, game.end_type, rows)


def play_game(bots, seed, game_id=0, logger=None):
    players = [bot.create(i, seed) for i, bot in enumerate(bots)]
    analytics = GameAnalytics(len(players))

    def log_event(entry):
        analytics.collect_log(entry)
        if isinstance(entry, EndLog):
            announce_end(game, entry, game_id)
            if logger is print:
                return
        if logger is not None:
            logger(entry)

    game = Game(players, seed, record=False, logger=log_event)
    analytics.start(game)
    prepare_bots(game)
    actions = [0] * len(players)
    while game.phase != "end":
        seat = game.actor.id
        snapshot = analytics.before_action(game)
        action = bot_step(game)
        analytics.after_action(game, snapshot, action)
        actions[seat] += 1
    return results(game, game_id, actions, analytics)


_worker_log_lock = None


def _init_worker(log_lock):
    global _worker_log_lock
    _worker_log_lock = log_lock


def _play_game_job(bots, seed, game_id, log_events):
    if not log_events:
        return play_game(bots, seed, game_id)

    def logger(*args, **kwargs):
        with _worker_log_lock:
            print(*args, **kwargs)

    return play_game(bots, seed, game_id, logger)


def run_tournament(config, skip=()):
    entries = config["bots"]
    if not isinstance(entries, list) or not 2 <= len(entries) <= 4:
        raise ValueError("Для турнира нужно от 2 до 4 ботов.")
    bots = [BotConfig(entry.get("name", f"Бот {i + 1}"), entry["class"], entry.get("config", {}))
            for i, entry in enumerate(entries)]
    if any(not isinstance(b.name, str) or not b.name.strip() for b in bots):
        raise ValueError("Укажите имя каждого бота.")
    if len({b.name for b in bots}) != len(bots):
        raise ValueError("Имена ботов в турнире должны различаться.")

    count = config["round_count"]  # в исходном TOML это количество партий
    start = config.get("seed_start", 0)
    if type(count) is not int or count < 1:
        raise ValueError("Укажите положительное число партий.")
    if type(start) is not int or start < 0 or start + count - 1 > UINT32:
        raise ValueError("Проверьте диапазон seed.")

    workers = config.get("workers", 1)
    if type(workers) is not int or workers < 1:
        raise ValueError("Укажите положительное число процессов.")
    log_events = bool(config.get("log_round_events"))

    skip = set(skip)
    def schedule():
        for game_id in range(count):
            if game_id in skip:
                continue
            # Каждая партия получает новый seed и случайную рассадку.
            seed = start + game_id
            seats = list(bots)
            random.Random(f"{seed}:seats").shuffle(seats)
            yield game_id, seats, seed

    if workers == 1:
        for game_id, seats, seed in schedule():
            yield play_game(seats, seed, game_id, print if log_events else None)
        return

    with ProcessPoolExecutor(max_workers=min(workers, max(1, count - len(skip))),
                             initializer=_init_worker,
                             initargs=(multiprocessing.Lock(),)) as pool:
        futures = [pool.submit(_play_game_job, seats, seed, game_id, log_events)
                   for game_id, seats, seed in schedule()]
        try:
            for future in futures:
                yield future.result()
        finally:
            for future in futures:
                future.cancel()


def standings(games):
    totals = {}
    for game in games:
        for bot in game.bots:
            row = totals.setdefault(bot.name, dict(
                name=bot.name, games=0, wins=0, draws=0, bankruptcies=0, places=0,
                turns_played=0, jail_turns=0, buy_opportunities=0, buys=0,
                auctions_with_bid=0, auctions_won=0,
                trade_attempts=0, trade_successes=0, build_actions=0,
                rent_received=0, rent_paid=0, price_ratio_sum=0.0, price_ratio_count=0,
                auctions_total=0))
            row["games"] += 1
            row["wins"] += bot.outcome == "winner"
            row["draws"] += bot.outcome == "draw"
            row["bankruptcies"] += bot.outcome == "bankrupt"
            row["places"] += bot.place
            for field in ("turns_played", "jail_turns", "buy_opportunities", "buys", "auctions_with_bid",
                          "auctions_won", "trade_attempts", "trade_successes", "build_actions",
                          "rent_received", "rent_paid", "price_ratio_sum", "price_ratio_count",
                          "auctions_total"):
                row[field] += getattr(bot, field)
            if bot.llm_requests is not None:
                for key in LLM_COUNTERS:
                    stat = "llm_" + key
                    row[stat] = row.get(stat, 0) + (getattr(bot, stat) or 0)
                row.setdefault("llm_games", []).append(dict(
                    game_id=game.game_id, seed=game.seed, rounds=game.rounds, place=bot.place,
                    result=bot.llm_result,
                    **{key: getattr(bot, "llm_" + key) or 0 for key in LLM_COUNTERS},
                ))

    rows = []
    for row in totals.values():
        rows.append(dict(
            name=row["name"], games=row["games"], wins=row["wins"], draws=row["draws"],
            bankruptcies=row["bankruptcies"],
            win_rate=row["wins"] / row["games"],
            avg_place=row["places"] / row["games"],
            buy_rate=ratio(row["buys"], row["buy_opportunities"]),
            auction_success_rate=ratio(row["auctions_won"], row["auctions_total"]),
            trade_success_rate=ratio(row["trade_successes"], row["trade_attempts"]),
            builds_per_turn=ratio(row["build_actions"], row["turns_played"]),
            net_rent_per_turn=ratio(row["rent_received"] - row["rent_paid"],
                                    row["turns_played"]),
            # Только лоты с аукционов и сделок; покупки с клетки идут по номиналу.
            avg_price_ratio=ratio(row["price_ratio_sum"], row["price_ratio_count"]),
            jail_turns=row["jail_turns"],
            jail_turn_rate=ratio(row["jail_turns"], row["turns_played"]),
            **{key: value for key, value in row.items() if key.startswith("llm_")},
        ))
    return sorted(rows, key=lambda row: (-row["win_rate"], row["avg_place"]))


def format_table(headers, rows, tab=8):
    """Выравнивает колонки по табуляциям шириной tab пробелов."""
    table = [list(map(str, headers))] + [list(map(str, row)) for row in rows]
    widths = [max(len(row[i]) for row in table) for i in range(len(headers))]
    widths = [((width + 2 + tab - 1) // tab) * tab for width in widths]
    lines = []
    for row in table:
        cells = [cell.ljust(widths[i]) for i, cell in enumerate(row[:-1])]
        lines.append("".join(cells) + row[-1])
    return "\n".join(lines)


def format_pct(value):
    return "—" if value is None else f"{value:.1%}"


def format_num(value, digits=2, signed=False):
    if value is None:
        return "—"
    return f"{value:+.{digits}f}" if signed else f"{value:.{digits}f}"


PLAYER_COLUMNS = ["game_id", "seed", "rounds", "end_type"] + [f.name for f in fields(BotStats)]
GAME_COLUMNS = ["game_id", "seed", "rounds", "end_type"]
STANDINGS_COLUMNS = ["name", "games", "wins", "draws", "bankruptcies", "win_rate", "avg_place",
                     "buy_rate", "auction_success_rate", "trade_success_rate", "builds_per_turn",
                     "net_rent_per_turn", "avg_price_ratio", "jail_turns", "jail_turn_rate",
                     *("llm_" + key for key in LLM_COUNTERS)]
SAVE_EVERY = 10
SAVE_INTERVAL = 5.0


def save_tournament(out_dir, games):
    out_dir = Path(out_dir)
    player_rows = []
    game_rows = []
    for game in sorted(games, key=lambda g: g.game_id):
        game_rows.append(dict(game_id=game.game_id, seed=game.seed, rounds=game.rounds,
                              end_type=game.end_type))
        for bot in game.bots:
            player_rows.append(dict(game_id=game.game_id, seed=game.seed, rounds=game.rounds,
                                    end_type=game.end_type, **asdict(bot)))
    write_csv(out_dir / "players.csv", PLAYER_COLUMNS, player_rows)
    write_csv(out_dir / "games.csv", GAME_COLUMNS, game_rows)
    write_csv(out_dir / "standings.csv", STANDINGS_COLUMNS,
              [{key: row.get(key) for key in STANDINGS_COLUMNS} for row in standings(games)])


def load_games(out_dir):
    """Восстанавливает завершённые партии из players.csv для --resume."""
    path = Path(out_dir) / "players.csv"
    if not path.exists():
        return []
    games = {}
    with open(path, encoding="utf-8", newline="") as file:
        for row in csv.DictReader(file):
            game_id = int(row["game_id"])
            game = games.setdefault(game_id, GameStats(
                game_id, int(row["seed"]), int(row["rounds"]), row["end_type"], []))
            game.bots.append(BotStats(
                name=row["name"], seat=int(row["seat"]), outcome=row["outcome"],
                place=int(row["place"]), cash=int(row["cash"]), capital=int(row["capital"]),
                action_count=int(row["action_count"]),
                bankruptcy_reason=row["bankruptcy_reason"] or None,
                turns_played=int(row.get("turns_played") or 0),
                jail_turns=int(row.get("jail_turns") or 0),
                buy_opportunities=int(row.get("buy_opportunities") or 0),
                buys=int(row.get("buys") or 0),
                auctions_with_bid=int(row.get("auctions_with_bid") or 0),
                auctions_won=int(row.get("auctions_won") or 0),
                trade_attempts=int(row.get("trade_attempts") or 0),
                trade_successes=int(row.get("trade_successes") or 0),
                build_actions=int(row.get("build_actions") or 0),
                rent_received=int(row.get("rent_received") or 0),
                rent_paid=int(row.get("rent_paid") or 0),
                price_ratio_sum=float(row.get("price_ratio_sum") or 0),
                price_ratio_count=int(row.get("price_ratio_count") or 0),
                auctions_total=int(row.get("auctions_total") or 0),
                llm_result=row.get("llm_result") or None,
                **{"llm_" + key: int(row["llm_" + key]) for key in LLM_COUNTERS
                   if row.get("llm_" + key)}))
    return [games[game_id] for game_id in sorted(games)]


def resolve_paths(target):
    path = Path(target)
    if path.is_dir():
        return path / "tournament.toml", path
    return path, path.parent


def play_tournament(config, out_dir, resume=False, extra_csv=None, target=None):
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    games = load_games(out_dir) if resume else []
    count = config["round_count"]
    games = [game for game in games if game.game_id < count]
    completed = {game.game_id for game in games}

    save_every = max(SAVE_EVERY, count // 20)
    pending = 0
    dirty = False
    last_save = time.monotonic()

    def flush():
        nonlocal pending, dirty, last_save
        if dirty:
            save_tournament(out_dir, games)
            dirty = False
        pending = 0
        last_save = time.monotonic()

    try:
        for game in run_tournament(config, skip=completed):
            games.append(game)
            pending += 1
            dirty = True
            if pending >= save_every or time.monotonic() - last_save >= SAVE_INTERVAL:
                flush()
    except (Exception, KeyboardInterrupt):
        flush()
        print(f"Турнир остановлен. Завершено партий: {len(games)} из {count}. "
              f"Продолжить: python3 tournament.py {target or out_dir} --resume", file=sys.stderr)
        raise
    else:
        flush()
    if extra_csv:
        player_rows = []
        for game in sorted(games, key=lambda g: g.game_id):
            for bot in game.bots:
                player_rows.append(dict(game_id=game.game_id, seed=game.seed, rounds=game.rounds,
                                        end_type=game.end_type, **asdict(bot)))
        write_csv(extra_csv, PLAYER_COLUMNS, player_rows)
    return games


def save_charts(games, out_dir):
    """Строит диаграммы турнира; без matplotlib турнир всё равно завершён."""
    try:
        files = build_charts(games, out_dir)
    except ImportError:
        print("Диаграммы не построены: установите matplotlib (pip install matplotlib).",
              file=sys.stderr)
        return False
    print(f"Диаграммы сохранены ({len(files)} файлов): {Path(out_dir).resolve()}")
    return True


def main():
    parser = argparse.ArgumentParser(description="Сыграть турнир ботов.")
    parser.add_argument("file", nargs="?", default="tournament.toml",
                        help="Папка турнира с tournament.toml или путь к TOML")
    parser.add_argument("--csv", help="Дополнительно сохранить статистику игроков в этот CSV")
    parser.add_argument("--workers", type=int, help="Число процессов для партий (по умолчанию из TOML)")
    parser.add_argument("--resume", action="store_true", help="Продолжить партии из CSV в папке")
    parser.add_argument("--no-charts", action="store_true",
                        help="Не строить диаграммы после турнира")
    parser.add_argument("--charts-only", action="store_true",
                        help="Только построить диаграммы по сохранённым CSV, без запуска партий")
    args = parser.parse_args()
    config_path, out_dir = resolve_paths(args.file)
    if args.charts_only:
        games = load_games(out_dir)
        if not games:
            parser.error(f"В папке {out_dir} нет сохранённых партий для диаграмм.")
        if not save_charts(games, out_dir):
            raise SystemExit(1)
        return
    with open(config_path, "rb") as file:
        config = tomllib.load(file)["config"]
    if args.workers is not None:
        config["workers"] = args.workers

    try:
        games = play_tournament(config, out_dir, resume=args.resume, extra_csv=args.csv,
                                target=args.file)
    except KeyboardInterrupt:
        # play_tournament уже сохранил партии и подсказал команду для --resume.
        raise SystemExit(130) from None
    if config.get("verbose_log"):
        for game in games:
            print(game)
    headers = ["Бот", "Партий", "Побед", "Ничьих", "Банкротств", "Доля побед", "Среднее место",
               "Покупки", "Аукционы", "Сделки", "Стройка/ход", "Рента/ход", "Цена/номинал",
               "Запросов ИИ", "С ошибкой", "Модель", "Python", "Tools", "Fallback", "Лимит"]
    rows = [[row["name"], row["games"], row["wins"], row["draws"], row["bankruptcies"],
             f'{row["win_rate"]:.1%}', f'{row["avg_place"]:.2f}',
             format_pct(row["buy_rate"]), format_pct(row["auction_success_rate"]),
             format_pct(row["trade_success_rate"]), format_num(row["builds_per_turn"]),
             format_num(row["net_rent_per_turn"], signed=True),
             format_num(row["avg_price_ratio"]),
             *(row.get("llm_" + key, "—") for key in LLM_COUNTERS)] for row in standings(games)]
    print(format_table(headers, rows, tab=10))
    if not args.no_charts and config.get("charts", True):
        save_charts(games, out_dir)


if __name__ == "__main__":
    main()
