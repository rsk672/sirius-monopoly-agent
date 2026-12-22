"""Турнир без браузера. Пример: python3 tournament.py tournament.toml."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from dataclasses import asdict, dataclass, fields
import os
from pathlib import Path
import random
import sys
import tempfile
import threading
import time
import tomllib

from bots.bots import BotConfig, bot_step
from engine import Game, UINT32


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


@dataclass
class GameStats:
    game_id: int
    seed: int
    rounds: int
    end_type: str
    bots: list[BotStats]


def results(game, game_id, actions):
    """Порядок игроков не меняется. Номер места вычисляем отдельно."""
    capital = [game.worth(p) for p in game.players]
    eliminated = list(game.bankruptcies)
    rows = []
    for p in game.players:
        if p.out:
            outcome = "bankrupt"
            place = len(game.players) - eliminated.index(p.id)
        else:
            place = 1 + sum(not q.out and capital[q.id] > capital[p.id] for q in game.players)
            outcome = "lower_capital"
            if p.id in game.winner_ids:
                outcome = "winner" if len(game.winner_ids) == 1 else "draw"
        rows.append(BotStats(p.name, p.id, outcome, place, p.cash, capital[p.id],
                             actions[p.id], game.bankruptcies.get(p.id)))
    return GameStats(game_id, game.seed, game.round, game.end_type, rows)


def play_game(bots, seed, game_id=0, logger=None):
    players = [bot.create(i, seed) for i, bot in enumerate(bots)]
    game = Game(players, seed, record=False, logger=logger)
    actions = [0] * len(players)
    while game.phase != "end":
        seat = game.actor.id
        bot_step(game)
        actions[seat] += 1
    return results(game, game_id, actions)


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
        raise ValueError("Укажите положительное число потоков.")
    log_lock = threading.Lock()

    def logger(*args, **kwargs):
        with log_lock:
            print(*args, **kwargs)

    if not config.get("log_round_events"):
        logger = None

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
            yield play_game(seats, seed, game_id, logger)
        return

    with ThreadPoolExecutor(max_workers=min(workers, max(1, count - len(skip)))) as pool:
        futures = [pool.submit(play_game, seats, seed, game_id, logger)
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
            row = totals.setdefault(bot.name, dict(name=bot.name, games=0, wins=0, draws=0,
                                                   bankruptcies=0, places=0))
            row["games"] += 1
            row["wins"] += bot.outcome == "winner"
            row["draws"] += bot.outcome == "draw"
            row["bankruptcies"] += bot.outcome == "bankrupt"
            row["places"] += bot.place

    for row in totals.values():
        row["win_rate"] = row["wins"] / row["games"]
        row["avg_place"] = row.pop("places") / row["games"]
    return sorted(totals.values(), key=lambda row: (-row["win_rate"], row["avg_place"]))


def format_table(headers, rows, tab=8):
    """Выравнивает колонки по табуляциям шириной tab пробелов."""
    table = [list(map(str, headers))] + [list(map(str, row)) for row in rows]
    widths = [max(len(row[i]) for row in table) for i in range(len(headers))]
    widths = [((width + tab - 1) // tab) * tab for width in widths]
    lines = []
    for row in table:
        cells = [cell.ljust(widths[i]) for i, cell in enumerate(row[:-1])]
        lines.append("".join(cells) + row[-1])
    return "\n".join(lines)


PLAYER_COLUMNS = ["game_id", "seed", "rounds", "end_type"] + [f.name for f in fields(BotStats)]
GAME_COLUMNS = ["game_id", "seed", "rounds", "end_type"]
STANDINGS_COLUMNS = ["name", "games", "wins", "draws", "bankruptcies", "win_rate", "avg_place"]


def write_csv(path, columns, rows):
    """Атомарно записывает CSV, чтобы обрыв не оставил половину файла."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(5):
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", dir=path.parent,
                                         prefix=f".{path.name}.", suffix=".tmp", delete=False) as file:
            writer = csv.DictWriter(file, fieldnames=columns)
            writer.writeheader()
            writer.writerows(rows)
            temp_name = file.name
        try:
            os.replace(temp_name, path)
            return
        except PermissionError:
            # На Windows файл может быть кратковременно занят антивирусом/индексатором.
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            if attempt == 4:
                raise
            time.sleep(0.1 * (attempt + 1))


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
    write_csv(out_dir / "standings.csv", STANDINGS_COLUMNS, standings(games))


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
                bankruptcy_reason=row["bankruptcy_reason"] or None))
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
    try:
        for game in run_tournament(config, skip=completed):
            games.append(game)
            save_tournament(out_dir, games)
    except (Exception, KeyboardInterrupt):
        print(f"Турнир остановлен. Завершено партий: {len(games)} из {count}. "
              f"Продолжить: python3 tournament.py {target or out_dir} --resume", file=sys.stderr)
        raise
    if extra_csv:
        player_rows = []
        for game in sorted(games, key=lambda g: g.game_id):
            for bot in game.bots:
                player_rows.append(dict(game_id=game.game_id, seed=game.seed, rounds=game.rounds,
                                        end_type=game.end_type, **asdict(bot)))
        write_csv(extra_csv, PLAYER_COLUMNS, player_rows)
    return games


def main():
    parser = argparse.ArgumentParser(description="Сыграть турнир ботов.")
    parser.add_argument("file", nargs="?", default="tournament.toml",
                        help="Папка турнира с tournament.toml или путь к TOML")
    parser.add_argument("--csv", help="Дополнительно сохранить статистику игроков в этот CSV")
    parser.add_argument("--workers", type=int, help="Число потоков для партий (по умолчанию из TOML)")
    parser.add_argument("--resume", action="store_true", help="Продолжить партии из CSV в папке")
    args = parser.parse_args()
    config_path, out_dir = resolve_paths(args.file)
    with open(config_path, "rb") as file:
        config = tomllib.load(file)["config"]
    if args.workers is not None:
        config["workers"] = args.workers

    games = play_tournament(config, out_dir, resume=args.resume, extra_csv=args.csv,
                            target=args.file)
    if config.get("verbose_log"):
        for game in games:
            print(game)
    headers = ["Бот", "Партий", "Побед", "Ничьих", "Банкротств", "Доля побед", "Среднее место"]
    rows = [[row["name"], row["games"], row["wins"], row["draws"], row["bankruptcies"],
             f'{row["win_rate"]:.1%}', f'{row["avg_place"]:.2f}'] for row in standings(games)]
    print(format_table(headers, rows))


if __name__ == "__main__":
    main()
