"""Обучить модель без трёх дорогих прогнозов, сохранив формат исходных весов.

python -m ml.cheap_model runs/data runs/models/four20.json
"""

import argparse
import json
from pathlib import Path

from ml.features import FORECAST_INDICES
from ml.train_softmax import evaluate_records, fit_softmax


def records(files):
    for path in files:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line)
                for player in row["players"]:
                    for index in FORECAST_INDICES:
                        player["features"][index] = 0.0
                yield row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path, help="Папка с играми из ml.collect_games")
    parser.add_argument("out", type=Path, help="Файл для новых весов")
    args = parser.parse_args()
    games = sorted(args.data.glob("*.jsonl"), key=lambda p: int(p.stem))
    if len(games) < 10:
        parser.error("Нужно хотя бы 10 файлов с партиями")

    # Один файл — одна партия. Все снимки партии остаются в одной выборке.
    train_end = len(games) * 8 // 10
    val_end = len(games) * 9 // 10
    model = fit_softmax(records(games[:train_end]), model_version="four_players_20")
    if not model.metadata["fit"]["converged"]:
        raise RuntimeError(model.metadata["fit"]["message"])
    model.save(args.out)
    print("validation", evaluate_records(model, records(games[train_end:val_end])))
    print("test", evaluate_records(model, records(games[val_end:])))


if __name__ == "__main__":
    main()
