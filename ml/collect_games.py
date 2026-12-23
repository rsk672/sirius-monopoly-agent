"""Быстрая выборка из партий на четверых. Одна метка победителя на траекторию.

python -m ml.collect_games runs/data --games 3000 --workers 4

Каждая строка — снимок, каждый файл — одна игра. Повторный запуск
пропускает уже записанные игры. При смене правил укажите новую папку.
"""
import argparse
import json
import random
import time
from concurrent.futures import ProcessPoolExecutor
from copy import copy
from pathlib import Path

from bots.bots import BotConfig, bot_step
from engine import Game
from ml.features import FEATURE_SCHEMA_VERSION, feature_vector

FOURTH = ("experienced", "math", "hunter", "build", "smart")
ROUNDS = (3, 6, 10, 15, 20, 30, 40, 60, 90, 130, 170, 195)


def snapshot(game, codes):
    # Записываем только числа. До конца партии результат ещё неизвестен.
    view = copy(game)
    view._ml_cache = {}
    players = []
    for p in view.players:
        if p.out:
            continue
        players.append(dict(id=p.id, active=True, features=feature_vector(view, p)))
    return dict(position_id=f"{game.seed}-{game.round}",
                source_game_id=f"game-{game.seed}", source_seed=game.seed,
                completed_rounds=game.round - 1, active_player_count=len(players),
                player_count=4, lineup=codes, active=game.active,
                feature_schema_version=FEATURE_SCHEMA_VERSION, players=players,
                total_continuations=1)


def collect(seed):
    codes = ["experienced", "math", "hunter", FOURTH[seed % len(FOURTH)]]
    random.Random(f"{seed}:seats").shuffle(codes)
    players = [BotConfig(f"{code}_{i}", code, {}).create(i, seed)
               for i, code in enumerate(codes)]
    game = Game(players, seed, record=False)
    positions = []
    last_turn = None
    target = {}
    while game.phase != "end":
        key = (game.round, game.active)
        if key != last_turn and game.phase == "roll":
            last_turn = key
            if game.round in ROUNDS:
                if game.round not in target:
                    # Выбираем место независимо от бросков и стратегии.
                    live = [p.id for p in game.players if not p.out]
                    target[game.round] = random.Random(f"pick:{seed}:{game.round}").choice(live)
                if target[game.round] == game.active:
                    positions.append(snapshot(game, codes))
        bot_step(game)
    if len(game.winner_ids) != 1:
        return []  # В ничьей нет единственного победителя.
    for row in positions:
        for p in row["players"]:
            p["wins"] = int(p["id"] == game.winner_ids[0])
    return positions


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--games", type=int, default=3000)
    parser.add_argument("--start", type=int, default=730000)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    if args.games < 1 or args.workers < 1:
        parser.error("Число партий и процессов должно быть положительным")
    args.directory.mkdir(parents=True, exist_ok=True)
    seeds = range(args.start, args.start + args.games)
    # Отдельный файл на источник. Незаконченные игры можно пересчитать.
    missing = [s for s in seeds if not (args.directory / f"{s}.jsonl").exists()]
    print(f"Осталось партий {len(missing)} из {len(seeds)}", flush=True)
    start = time.perf_counter()
    total = 0
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        results = pool.map(collect, missing, chunksize=4)
        for i, (seed, rows) in enumerate(zip(missing, results, strict=True), 1):
            tmp = args.directory / f"{seed}.tmp"
            tmp.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows),
                           encoding="utf-8")
            tmp.replace(args.directory / f"{seed}.jsonl")
            total += len(rows)
            if i % 200 == 0 or i == len(missing):
                print(i, "games", total, "positions", round(time.perf_counter()-start, 2), "s", flush=True)


if __name__ == "__main__":
    main()
