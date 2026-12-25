"""CEM подбирает коэффициенты стратегии по доле побед в полных партиях."""

import math
import random

from bots.bots import BotConfig, bot_step
from engine import Game

OPPONENTS = {
    "A": ("experienced", "math", "hunter"),
    "B": ("hunter", "smart", "build"),
    "C": ("experienced", "math", "smart"),
}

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


def play(job):
    """За победу даём одно очко. При ничьей победители делят его поровну."""
    model_path, policy, group, seed = job
    codes = list(OPPONENTS[group])
    random.Random(f"order-{group}-{seed}").shuffle(codes)
    seat = seed % 4
    codes.insert(seat, "arena")
    players = []
    for i, code in enumerate(codes):
        if i == seat:
            bot = BotConfig("candidate", code, {"model_path": model_path, "policy": policy})
        else:
            bot = BotConfig(f"{code}_{i}", code, {})
        players.append(bot.create(i, seed))
    game = Game(players, seed, record=False)
    while game.phase != "end":
        bot_step(game)
    return 1 / len(game.winner_ids) if seat in game.winner_ids else 0.0


def win_rates(pool, model_path, policies, start, count, group="A"):
    # Все кандидаты играют на одних стартах с одинаковой рассадкой.
    jobs = ((model_path, p, group, seed) for p in policies for seed in range(start, start + count))
    points = list(pool.map(play, jobs, chunksize=4))
    return [sum(points[i : i + count]) / count for i in range(0, len(points), count)]


def train(pool, model_path, quick=False):
    """В каждом поколении оставляем лучшую четверть кандидатов."""
    size, games, generations = (4, 4, 1) if quick else (16, 40, 9)
    rng = random.Random(418)
    center = {k: math.log(v[0]) for k, v in SPACE.items()}
    sd = {k: v[1] for k, v in SPACE.items()}
    finalists = [{}]  # В финал проходит и исходная стратегия без настройки.

    for gen in range(generations):
        policies = [{k: math.exp(v) for k, v in center.items()}]
        policies += [candidate(center, sd, rng) for _ in range(size - 1)]
        scores = win_rates(pool, model_path, policies, 2_200_000 + gen * games, games)
        top = sorted(range(size), key=scores.__getitem__, reverse=True)[: size // 4]

        # Логарифмы позволяют менять положительные множители в обе стороны.
        for k in SPACE:
            best = [math.log(policies[i][k]) for i in top]
            avg = sum(best) / len(best)
            std = math.sqrt(sum((x - avg) ** 2 for x in best) / len(best))
            center[k] = 0.2 * center[k] + 0.8 * avg
            sd[k] = max(0.12, 0.25 * sd[k] + 0.75 * std)

        updated = {k: math.exp(v) for k, v in center.items()}
        finalists.extend([policies[top[0]], updated])
        print(f"Поколение {gen + 1}/{generations}, лучший результат {max(scores):.1%}", flush=True)

    scores = win_rates(pool, model_path, finalists, 2_400_000, 4 if quick else 128)
    return finalists[scores.index(max(scores))]
