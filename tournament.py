"""Турнир без браузера. Пример: python3 tournament.py tournament.toml."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from dataclasses import asdict, dataclass, fields
import threading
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


def run_tournament(config):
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
    if type(start) is not int or start < 0 or start + (count - 1) // len(bots) > UINT32:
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

    def schedule():
        for game_id in range(count):
            # Один seed на полный круг рассадок. Имя остаётся у бота при смене места.
            offset, shift = divmod(game_id, len(bots))
            seats = bots[shift:] + bots[:shift]
            yield game_id, seats, start + offset

    if workers == 1:
        for game_id, seats, seed in schedule():
            yield play_game(seats, seed, game_id, logger)
        return

    with ThreadPoolExecutor(max_workers=min(workers, count)) as pool:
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


def main():
    parser = argparse.ArgumentParser(description="Сыграть турнир ботов.")
    parser.add_argument("file", nargs="?", default="tournament.toml")
    parser.add_argument("--csv", help="Сохранить одну строку на игрока в каждой партии")
    parser.add_argument("--workers", type=int, help="Число потоков для партий (по умолчанию из TOML)")
    args = parser.parse_args()
    with open(args.file, "rb") as file:
        config = tomllib.load(file)["config"]
    if args.workers is not None:
        config["workers"] = args.workers

    games = list(run_tournament(config))
    if args.csv:
        with open(args.csv, "w", encoding="utf-8", newline="") as file:
            columns = ["game_id", "seed", "rounds", "end_type"] + [f.name for f in fields(BotStats)]
            writer = csv.DictWriter(file, fieldnames=columns)
            writer.writeheader()
            for game in games:
                for bot in game.bots:
                    writer.writerow(dict(game_id=game.game_id, seed=game.seed, rounds=game.rounds,
                                         end_type=game.end_type, **asdict(bot)))
    if config.get("verbose_log"):
        for game in games:
            print(game)
    headers = ["Бот", "Партий", "Побед", "Ничьих", "Банкротств", "Доля побед", "Среднее место"]
    rows = [[row["name"], row["games"], row["wins"], row["draws"], row["bankruptcies"],
             f'{row["win_rate"]:.1%}', f'{row["avg_place"]:.2f}'] for row in standings(games)]
    print(format_table(headers, rows))


if __name__ == "__main__":
    main()
