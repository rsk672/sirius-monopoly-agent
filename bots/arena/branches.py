"""Парная проверка: доиграть одну позицию после прямой покупки и после назначения торгов."""

import argparse
import csv
import json
import random
from concurrent.futures import ProcessPoolExecutor
from copy import deepcopy
from pathlib import Path

from bots.bots import BotConfig, bot_step
from engine import BOARD, Game

from .bench import seats
from .value import purchase_features


def finish(g, move, i, yield_lot=False):
    if not g.apply({"type": move}):
        raise ValueError(move)
    if yield_lot:
        while g.phase == "auction":
            if g.actor.id == i:
                if not g.apply({"type": "pass"}):
                    raise RuntimeError("Пас недоступен")
            else:
                bot_step(g)
    while g.phase != "end":
        bot_step(g)
    return int(i in g.winner_ids) / len(g.winner_ids)


def compare(job):
    seed, model, yield_lot = job
    i = seed % 4
    lineup = seats("A", seed, "arena")
    players = [
        BotConfig(
            "candidate" if s == i else f"{b}_{s}", b, {"model_path": model} if s == i else {}
        ).create(s, seed)
        for s, b in enumerate(lineup)
    ]
    g = Game(players, seed, record=False)
    # Выбор развилки до партии. Не отбираем удачные или выигранные траектории.
    skip = random.Random(f"branch-{seed}").randrange(4)
    while g.phase != "end":
        if g.phase == "buy" and g.actor.id == i and g.actor.cash >= BOARD[g.actor.pos].price:
            if skip == 0:
                x = purchase_features(g)
                old = g.actor.choose_action(g)["type"]
                direct = finish(deepcopy(g), "buy", i)
                auction = finish(g, "auction", i, yield_lot)
                return dict(seed=seed, old=old, buy=direct, auction=auction, **x)
            skip -= 1
        bot_step(g)


def main():
    import numpy as np

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("model", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--start", type=int, default=2600000)
    p.add_argument("--games", type=int, default=2400)
    p.add_argument("--workers", type=int, default=7)
    p.add_argument("--yield-lot", action="store_true")
    args = p.parse_args()
    if args.games < 1 or args.workers < 1:
        p.error("Число партий и процессов должно быть положительным.")
    args.out.mkdir(exist_ok=True, parents=True)
    jobs = [
        (seed, args.model, args.yield_lot) for seed in range(args.start, args.start + args.games)
    ]
    with (
        ProcessPoolExecutor(args.workers) as pool,
        (args.out / "branches.csv").open("x", newline="") as out,
    ):
        rows = []
        for r in pool.map(compare, jobs, chunksize=4):
            if r is None:
                continue
            if not rows:
                writer = csv.DictWriter(out, fieldnames=r.keys())
                writer.writeheader()
            writer.writerow(r)
            rows.append(r)
            if len(rows) % 500 == 0:
                out.flush()
                print(len(rows), flush=True)
    if not rows:
        p.error("Не удалось найти доступную покупку. Увеличьте число партий.")
    keys = [k for k in rows[0] if k not in ("seed", "old", "buy", "auction")]
    x = np.array([[r[k] for k in keys] for r in rows], float)
    y = np.array([r["buy"] - r["auction"] for r in rows], float)
    # Регрессия со штрафом на величину коэффициентов. Цель — разница наград за два действия.
    w = np.linalg.solve(x.T @ x + 25 * np.eye(len(keys)), x.T @ y)
    data = json.loads(args.model.read_text())
    data["yield_lot"] = args.yield_lot
    data["purchase_delta"] = dict(zip(keys, w.tolist()))
    (args.out / "paired.json").write_text(json.dumps(data, indent=2) + "\n")
    print(len(rows), "buy only", sum(y > 0), "auction only", sum(y < 0), "mean", y.mean())


if __name__ == "__main__":
    main()
