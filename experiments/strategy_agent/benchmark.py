"""Воспроизведение рейтинга. Все партии локальны, без сетевых обращений."""

import argparse
import csv
import json
import random
from collections import Counter
from itertools import permutations
from multiprocessing import get_context
from pathlib import Path

import engine
from bots import math_bot
from bots.bots import BotConfig
from bots.strategy_agent import PROFILES
from bots.strategy_agent.market import valid

CODES = {
    "X": "strategy_sonnet",
    "Y": "strategy_auto",
    "Z": "scout",
    "A": "arena",
    "E": "experienced",
    "M": "math",
    "B": "build",
    "H": "hunter",
    "S": "smart",
    "T": "trading",
    "P": "simple",
}


def make_game(order, seed, turns, method="X"):
    # Меняем лимит только в отдельном процессе симулятора.
    engine.ROUND_LIMIT = math_bot.ROUND_LIMIT = turns
    players = [
        BotConfig(k, CODES[method if k == "X" else k], {}).create(i, seed)
        for i, k in enumerate(order)
    ]
    return engine.Game(players, seed, record=False)


def run(job):
    pool, seed, order, turns, method = job
    game = make_game(order, seed, turns, method)
    players = game.players
    who = order.find("X")
    steps = sells = receipts = buys = paid = 0
    while game.phase != "end":
        a = game.actor.choose_action(game)
        steps += 1
        if game.phase == "reply" and a["type"] == "accept":
            t = game.trade
            if t["from"] == who:
                paid += t["price"]
                buys += 1
            if t["to"] == who:
                receipts += t["price"]
                sells += 1
        if steps > 80000 or not game.apply(a):
            raise RuntimeError(job, a)
    w = "".join(order[i] for i in game.winner_ids)
    return {
        "pool": pool,
        "seed": seed,
        "order": order,
        "mode": method,
        "limit": turns,
        "winner": w,
        "score": int("X" in w) / len(w),
        "end": game.end_type,
        "rounds": game.round,
        "actions": steps,
        "bankrupt": int(who >= 0 and players[who].out),
        "bought": buys,
        "paid": paid,
        "sold": sells,
        "receipts": receipts,
    }


def seats(code, n, start, training=False):
    s = ["".join(p) for p in permutations(code)]
    if n % len(s):
        raise ValueError(f"Используйте число партий, кратное {len(s)}")
    rng = random.Random(f"table-{start}-{code}" if training else f"{start}-table-{code}")
    for i in range(n):
        if i % len(s) == 0:
            rng.shuffle(s)
        yield start + i, s[i % len(s)]


def tasks(suite, count=None):
    if suite == "fixed":
        for j, p in enumerate(("XEM", "XEMB", "XAE", "XAMB")):
            for seed, order in seats(p, count or 480, 42100000 + 10000 * j, training=True):
                for m in "XYZ":
                    yield p, seed, order, 100, m
    if suite == "reference":
        for tag, rivals in zip("ABC", ("EMH", "HSB", "EMS")):
            for seed in range(4100000, 4100000 + (count or 480)):
                lineup = list(rivals)
                random.Random(f"order-{tag}-{seed}").shuffle(lineup)
                lineup.insert(seed % 4, "X")
                for m in "AXYZ":
                    yield tag, seed, "".join(lineup), 200, m
    if suite == "league":
        for j, p in enumerate(["XAEM", "XAEB", "XAMB", "XEMB", "AEMB"]):
            for seed, order in seats(p, count or 480, 52100000 + 10000 * j):
                for m in "XYZ" if "X" in p else "-":
                    yield p, seed, order, 100, m
    if suite == "duels":
        for j, opp in enumerate("AEMBHSTP"):
            for seed in range(52200000 + 10000 * j, 52200000 + 10000 * j + (count or 240)):
                for order in ["X" + opp, opp + "X"]:
                    for m in "XYZ" if opp in "AEMB" else "X":
                        yield opp, seed, order, 100, m
    if suite == "neutral":
        for j, p in enumerate(["XEMH", "XHSB", "XEMS"]):
            for seed, order in seats(p, count or 480, 52300000 + 10000 * j):
                for m in "AXYZ":
                    yield p, seed, order, 100, m

    if suite == "direct":
        for j, pair in enumerate(("EM", "EB", "MB", "EA", "MA", "BA")):
            for seed, order in seats(
                "XY" + pair, count or 480, 42000000 + 10000 * j, training=True
            ):
                yield pair, seed, order, 100, "X"
                yield pair, seed, order.translate(str.maketrans("XY", "YX")), 100, "X"


def install_candidates(alternatives):
    """Замена действует только внутри процессов этого эксперимента."""
    for table, plans in alternatives.items():
        PROFILES[table].update(plans)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "suite", choices=["league", "duels", "neutral", "reference", "direct", "fixed"]
    )
    parser.add_argument(
        "--count", type=int, help="Стартов на состав. Для лиги и очных игр кратно 24."
    )
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--offset", type=int, default=0, help="Сместить seed, сохранив рассадки")
    parser.add_argument(
        "--candidate", type=Path, action="append", default=[], help="Результат select_plan"
    )
    args = parser.parse_args()
    if args.count is not None and args.count < 1:
        parser.error("Нужно хотя бы одно начальное состояние")
    alternatives = {}
    for candidate in args.candidate:
        entry = json.loads(candidate.read_text(encoding="utf-8"))
        table = entry["table"]
        if table in alternatives:
            parser.error(f"Две замены для {table}")
        aliases = PROFILES[table]["names"].values()
        alternatives[table] = {k: valid(entry[k]["plan"], aliases) for k in ("hybrid", "numeric")}
    jobs = [(p, seed + args.offset, o, n, m) for p, seed, o, n, m in tasks(args.suite, args.count)]
    path = args.out or Path(args.suite + ".csv")
    if path.exists():
        parser.error(f"Файл {path} уже существует. Укажите новый путь в --out")
    temp = path.with_suffix(path.suffix + ".part")
    wins = Counter()
    games = Counter()
    print(args.suite, len(jobs), flush=True)
    with (
        get_context("spawn").Pool(
            args.workers, initializer=install_candidates, initargs=(alternatives,)
        ) as pool,
        temp.open("w", encoding="utf-8", newline="") as f,
    ):
        for i, row in enumerate(pool.imap(run, jobs, chunksize=4)):
            if not i:
                writer = csv.DictWriter(f, fieldnames=row)
                writer.writeheader()
            writer.writerow(row)
            # В order и winner X обозначает место испытуемого бота.
            for code in row["order"]:
                mode = row["mode"]
                key = (row["pool"], mode, mode if code == "X" else code)
                games[key] += 1
                wins[key] += int(code in row["winner"]) / len(row["winner"])
    temp.replace(path)
    print("Состав  Вариант  Игрок  Победы / игры")
    for key, n in sorted(games.items()):
        print(*key, f"{wins[key]:g} / {n} ({wins[key] / n:.1%})")
    print(path)


if __name__ == "__main__":
    main()
