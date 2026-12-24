"""Игры учителей. Для прогноза победы и отклика продавца нужны разные метки."""

import argparse
import json
import random
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from bots.bots import BotConfig, bot_step
from engine import BOARD, GROUPS, Game

SCHEDULE = (2, 4, 6, 8, 10, 12, 16, 20, 25, 30, 40, 50, 70, 100, 140, 180, 195)
SELL_GRID = (0.8, 1.0, 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.8, 2.0, 2.25, 2.5)


def snapshot(game):
    return [
        game.round,
        game.active,
        [p.cash if not p.out else -1 for p in game.players],
        game.owners.copy(),
        game.levels.copy(),
        game.mortgaged.copy(),
    ]


def offer_key(game, lot, buyer, price):
    group = GROUPS.get(BOARD[lot].group, ())
    completes = bool(group) and all(j == lot or game.owners[j] == buyer for j in group)
    shared = any(game.owners[j] == game.owners[lot] for j in group if j != lot)
    return int(completes), int(shared), round(100 * price / BOARD[lot].price)


def simulate(seed):
    rng = random.Random(f"data-{seed}")
    pool = ["math", "experienced", "hunter", "smart", "build"]
    codes = (
        ["experienced", "math", "hunter", rng.choice(pool)] if seed % 2 else rng.choices(pool, k=4)
    )
    rng.shuffle(codes)
    players = [BotConfig(f"{name}_{i}", name, {}).create(i, seed) for i, name in enumerate(codes)]
    game = Game(players, seed, record=False)
    samples, offers = [], []
    visited = 0
    probing = seed % 3 == 0
    last = None
    while game.phase != "end":
        if game.phase == "roll":
            if game.round != visited and game.round in SCHEDULE:
                visited = game.round
                samples.append(snapshot(game))
            # В трети партий случайно предлагаем разные цены для изучения отклика.
            key = game.round, game.active
            if probing and last != key and game.round <= 30 and rng.random() < 0.18:
                last = key
                lots = [j for j in game.sale_lots(game.actor) if not game.mortgaged[j]]
                if lots:
                    near = [
                        j
                        for j in lots
                        if any(
                            game.owners[k] == game.active for k in GROUPS.get(BOARD[j].group, ())
                        )
                    ]
                    j = rng.choice(near or lots)
                    price = round(BOARD[j].price * rng.choice(SELL_GRID))
                    group = offer_key(game, j, game.active, price)
                    if game.apply({"type": "offer", "lot": j, "price": price}):
                        response = bot_step(game)
                        offers.append((*group, response["type"]))
                        continue
        bot_step(game)
    return seed, codes, samples, offers, game.winner_ids


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--games", type=int, default=6000)
    parser.add_argument("--start", type=int, default=1400000)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    if args.games < 1 or args.workers < 1:
        parser.error("Число партий и процессов должно быть положительным.")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    total = prices = 0
    with ProcessPoolExecutor(args.workers) as pool, args.out.open("x") as out:
        for i, row in enumerate(
            pool.map(simulate, range(args.start, args.start + args.games), chunksize=6), 1
        ):
            total += len(row[2])
            prices += len(row[3])
            out.write(json.dumps(row, separators=(",", ":")) + "\n")
            if i % 500 == 0 or i == args.games:
                out.flush()
                print(i, total, prices, flush=True)


if __name__ == "__main__":
    main()
