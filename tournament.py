"""Турнир без браузера. Пример: python3 tournament.py tournament.toml."""
import argparse
import csv
from dataclasses import asdict, dataclass, fields
import tomllib

from bots.bots import BotConfig, bot_step, prepare_bots
from engine import Game, UINT32
from game_stats import announce_end, llm_stats, outcome
from logs import EndLog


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
    llm_requests: int | None = None
    llm_errors: int | None = None
    llm_result: str | None = None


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
            place = len(game.players) - eliminated.index(p.id)
        else:
            place = 1 + sum(not q.out and capital[q.id] > capital[p.id] for q in game.players)
        stats = llm_stats(game, p) or {}
        rows.append(BotStats(p.name, p.id, outcome(game, p), place, p.cash, capital[p.id],
                             actions[p.id], game.bankruptcies.get(p.id), stats.get("requests"),
                             stats.get("errors"), stats.get("result")))
    return GameStats(game_id, game.seed, game.round, game.end_type, rows)


def play_game(bots, seed, game_id=0, logger=None):
    players = [bot.create(i, seed) for i, bot in enumerate(bots)]

    def log_event(entry):
        if isinstance(entry, EndLog):
            announce_end(game, entry, game_id)
            if logger is print:
                return
        if logger is not None:
            logger(entry)

    game = Game(players, seed, record=False, logger=log_event)
    prepare_bots(game)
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

    logger = print if config.get("log_round_events") else None
    for game_id in range(count):
        # Один seed на полный круг рассадок. Имя остаётся у бота при смене места.
        offset, shift = divmod(game_id, len(bots))
        seats = bots[shift:] + bots[:shift]
        yield play_game(seats, start + offset, game_id, logger)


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
            if bot.llm_requests is not None:
                row["llm_requests"] = row.get("llm_requests", 0) + bot.llm_requests
                row["llm_errors"] = row.get("llm_errors", 0) + bot.llm_errors
                row.setdefault("llm_games", []).append(dict(
                    game_id=game.game_id, seed=game.seed, rounds=game.rounds, place=bot.place,
                    requests=bot.llm_requests, errors=bot.llm_errors, result=bot.llm_result,
                ))

    for row in totals.values():
        row["win_rate"] = row["wins"] / row["games"]
        row["avg_place"] = row.pop("places") / row["games"]
    return sorted(totals.values(), key=lambda row: (-row["win_rate"], row["avg_place"]))


def main():
    parser = argparse.ArgumentParser(description="Сыграть турнир ботов.")
    parser.add_argument("file", nargs="?", default="tournament.toml")
    parser.add_argument("--csv", help="Сохранить одну строку на игрока в каждой партии")
    args = parser.parse_args()
    with open(args.file, "rb") as file:
        config = tomllib.load(file)["config"]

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
    print("Бот\tПартий\tПобед\tНичьих\tБанкротств\tДоля побед\tСреднее место\tЗапросов ИИ\tС ошибкой")
    for row in standings(games):
        print(row["name"], row["games"], row["wins"], row["draws"], row["bankruptcies"],
              f'{row["win_rate"]:.1%}', f'{row["avg_place"]:.2f}', row.get("llm_requests", "—"),
              row.get("llm_errors", "—"), sep="\t")


if __name__ == "__main__":
    main()
