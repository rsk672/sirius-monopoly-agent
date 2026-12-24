"""Полный цикл обучения в новой папке. Встроенные веса остаются прежними."""

import argparse
import subprocess
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument(
        "--input", type=Path, help="Готовый games.jsonl. Если его нет, сгенерировать партии."
    )
    parser.add_argument(
        "--quick", action="store_true", help="Короткий прогон для проверки установки и форматов."
    )
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("Нужен хотя бы один процесс.")
    if args.input and not args.input.is_file():
        parser.error("Указанный games.jsonl не найден.")
    out = args.out
    if out.exists():
        parser.error(f"Уже существует {out}. Выберите новую папку для этого запуска.")
    out.mkdir(parents=True)
    workers = ["--workers", str(args.workers)]

    def run(module, *parts):
        command = [sys.executable, "-m", "bots.arena." + module, *map(str, parts)]
        print(" ".join(command), flush=True)
        subprocess.run(command, check=True)

    data_args = ["--games", "80"] if args.quick else []
    train_args = (
        ["--size", "4", "--games", "4", "--generations", "1", "--valid-games", "4"]
        if args.quick
        else []
    )
    branch_args = ["--games", "16"] if args.quick else []
    games = args.input or out / "games.jsonl"
    if not args.input:
        run("data", games, *workers, *data_args)
    run("fit", games, out / "value.json")
    run("predict", games, out / "prediction.csv", "--model", out / "value.json")
    run("train", out / "value.json", out / "cem", *workers, *train_args)
    run("branches", out / "cem" / "champion.json", out / "pairs", *workers, *branch_args)
    run("price_grid", out / "pairs" / "paired.json", out / "final.json")
    print(f"Новая модель записана в {out / 'final.json'}")


if __name__ == "__main__":
    main()
