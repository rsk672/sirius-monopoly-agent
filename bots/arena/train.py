"""Метод CEM. Оцениваем кандидатов на одних и тех же стартах и обновляем распределение."""

import argparse
import csv
import json
import math
import random
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from .bench import play

# Геометрический центр, масштаб в логарифмах и границы поиска.
SPACE = {
    "single": (1, 0.45, 0.15, 3),
    "pair": (1, 0.55, 0.2, 4),
    "finish": (1, 0.6, 0.25, 5),
    "station": (1, 0.72, 0.1, 6),
    "utility": (0.55, 0.7, 0.08, 3),
    "buy": (1, 0.5, 0.15, 4),
    "bid": (0.65, 0.65, 0.1, 4),
    "trade": (1, 0.5, 0.15, 4),
    "initiate": (0.65, 0.55, 0.08, 3),
    "keep": (1.5, 0.75, 0.3, 12),
    "build": (1, 0.6, 0.25, 6),
    "redeem": (1, 0.6, 0.2, 6),
    "liquidity": (2.0, 1.2, 0.15, 32),
    "counter": (0.35, 1, 0.01, 1),
}


def candidate(center, spread, rng):
    return {
        k: max(lo, min(hi, math.exp(rng.gauss(center[k], spread[k]))))
        for k, (_, _, lo, hi) in SPACE.items()
    }


def reward(rows):
    return sum(row["win"] for row in rows) / len(rows)


def tournament(pool, model_path, policies, start, count):
    jobs = [
        ("A", s, "arena", {"model_path": model_path, "policy": p})
        for p in policies
        for s in range(start, start + count)
    ]
    rows = list(pool.map(play, jobs, chunksize=4))
    return [reward(rows[i : i + count]) for i in range(0, len(rows), count)]


def train(args):
    model = json.loads(args.value.read_text())
    out = args.out
    out.mkdir(exist_ok=True, parents=True)
    if args.capital:
        # Контрольный опыт. Ценность равна капиталу. Политика обучается заново.
        model["weights"] = {k: float(k in ("cash", "estate")) for k in model["weights"]}
        model["valuation"] = "capital"
        # Метрики прогноза победы относятся к исходным весам, а не к капиталу.
        for split in ("validation", "test"):
            model["data"].pop(split, None)
        args.value = out / "capital_value.json"
        with args.value.open("x") as f:
            json.dump(model, f, indent=2)
    rng = random.Random(args.seed)
    center = {k: math.log(v[0]) for k, v in SPACE.items()}
    sd = {k: v[1] for k, v in SPACE.items()}
    finalists = [{}]
    with (
        ProcessPoolExecutor(args.workers) as pool,
        (out / "training.csv").open("x", newline="") as f,
    ):
        writer = csv.writer(f)
        writer.writerow(["generation", "start_seed", "games", "win_rate", *SPACE])
        for gen in range(args.generations):
            start = args.start + gen * args.games
            policies = [{k: math.exp(v) for k, v in center.items()}]
            policies += [candidate(center, sd, rng) for _ in range(args.size - 1)]
            scores = tournament(pool, args.value, policies, start, args.games)
            for s, p in zip(scores, policies):
                writer.writerow([gen, start, args.games, s, *p.values()])
            f.flush()
            # CEM: подгоняем центр и разброс по верхней четверти популяции.
            top = sorted(range(len(scores)), key=scores.__getitem__, reverse=True)[: args.size // 4]
            for k in SPACE:
                best = [math.log(policies[i][k]) for i in top]
                avg = sum(best) / len(best)
                std = math.sqrt(sum((x - avg) ** 2 for x in best) / len(best))
                center[k] = 0.2 * center[k] + 0.8 * avg
                sd[k] = max(0.12, 0.25 * sd[k] + 0.75 * std)
            updated = {k: math.exp(v) for k, v in center.items()}
            finalists.extend([policies[top[0]], updated])
            print(
                gen,
                "mean",
                round(sum(scores) / len(scores), 3),
                "top",
                max(scores),
                {k: round(v, 2) for k, v in updated.items()},
                flush=True,
            )
            (out / "current.json").write_text(
                json.dumps({**model, "policy": updated}, indent=2) + "\n"
            )
        # На общих отложенных стартах сравниваем только финалистов.
        scores = tournament(pool, args.value, finalists, args.valid_start, args.valid_games)
        selected = max(range(len(scores)), key=scores.__getitem__)
        (out / "selection.json").write_text(
            json.dumps(
                {"policies": finalists, "rates": scores, "chosen": selected, "args": vars(args)},
                default=str,
                indent=2,
            )
            + "\n"
        )
        model["policy"] = finalists[selected]
        (out / "champion.json").write_text(json.dumps(model, indent=2) + "\n")
        print("selected", selected, scores, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("value", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--seed", type=int, default=418)
    parser.add_argument("--start", type=int, default=2200000)
    parser.add_argument("--size", type=int, default=16)
    parser.add_argument("--games", type=int, default=40)
    parser.add_argument("--generations", type=int, default=9)
    parser.add_argument("--valid-start", type=int, default=2400000)
    parser.add_argument("--valid-games", type=int, default=128)
    parser.add_argument("--workers", type=int, default=7)
    parser.add_argument(
        "--capital",
        action="store_true",
        help="Вместо обученной оценки позиции использовать капитал.",
    )
    args = parser.parse_args()
    if args.size < 4 or min(args.games, args.generations, args.valid_games, args.workers) < 1:
        parser.error("Нужно хотя бы 4 кандидата и положительные числа запусков.")
    last_train = args.start + args.games * args.generations
    if args.valid_start < last_train and args.start < args.valid_start + args.valid_games:
        parser.error("Диапазоны seed обучения и выбора финалиста пересекаются.")
    train(args)
