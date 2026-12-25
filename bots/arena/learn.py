"""Полный цикл обучения ArenaBot. Запуск из корня проекта через python -m bots.arena.learn."""

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from .data import collect
from .fit import fit_model
from .train import OPPONENTS, train, win_rates


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="Новая папка для данных и весов")
    parser.add_argument("--input", type=Path, help="Использовать готовый games.jsonl")
    parser.add_argument("--quick", action="store_true", help="Короткая проверка всей цепочки")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("Нужен хотя бы один процесс.")
    if args.input and not args.input.is_file():
        parser.error("Указанный games.jsonl не найден.")
    if args.out.exists():
        parser.error("Выберите новую папку для этого запуска.")
    args.out.mkdir(parents=True)

    games = args.input or args.out / "games.jsonl"
    if not args.input:
        print("Собираем партии алгоритмических ботов", flush=True)
        collect(games, 80 if args.quick else 6000, args.workers)

    model = fit_model(games)
    initial = args.out / "value.json"
    initial.write_text(json.dumps(model, indent=2) + "\n", encoding="utf-8")
    with ProcessPoolExecutor(args.workers) as pool:
        model["policy"] = train(pool, initial, args.quick)
        final = args.out / "champion.json"
        final.write_text(json.dumps(model, indent=2) + "\n", encoding="utf-8")
        print(f"Готовые веса — {final}", flush=True)

        # Эти старты не участвуют ни в обучении, ни в выборе финалиста.
        policies = [{}, model["policy"]]
        count = 4 if args.quick else 480
        base_total = tuned_total = 0.0
        for group in OPPONENTS:
            before, after = win_rates(pool, initial, policies, 4_100_000, count, group)
            base_total += before
            tuned_total += after
            print(f"Состав {group}, до CEM {before:.2%}, после {after:.2%}", flush=True)
        n = len(OPPONENTS)
        print(
            f"Итого по {n * count} партий, до CEM {base_total / n:.2%}, после {tuned_total / n:.2%}"
        )


if __name__ == "__main__":
    main()
