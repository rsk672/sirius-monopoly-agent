"""Загрузка и агрегированная статистика JSONL-датасета."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path


def load_records(path: str | Path) -> list[dict]:
    """Прочитать все непустые JSONL-записи датасета."""
    records = []
    with open(path, encoding="utf-8") as file:
        for line_number, line in enumerate(file, 1):
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as error:
                raise ValueError(
                    f"Некорректный JSON в строке {line_number} файла {path}."
                ) from error
    return records


def dataset_stats(records: list[dict]) -> dict:
    """Сводная статистика по записям датасета."""
    records = list(records)
    player_counts = Counter(r["player_count"] for r in records)
    active_counts = Counter(r["active_player_count"] for r in records)
    rounds = Counter(r["completed_rounds"] for r in records)
    source_attempts = [r.get("source_game_attempts", 1) for r in records]
    return {
        "positions": len(records),
        "player_counts": dict(sorted(player_counts.items())),
        "active_player_counts": dict(sorted(active_counts.items())),
        "rounds_min": min(rounds) if rounds else None,
        "rounds_max": max(rounds) if rounds else None,
        "completed_rounds": dict(sorted(rounds.items())),
        "total_continuations": sum(
            r["total_continuations"] for r in records),
        "attempted_continuations": sum(
            r["attempted_continuations"] for r in records),
        "discarded_draws": sum(r["discarded_draws"] for r in records),
        "positions_with_snapshot": sum(
            bool(r.get("snapshot_b64")) for r in records),
        "source_game_attempts": sum(source_attempts),
        "positions_requiring_source_retry": sum(
            attempts > 1 for attempts in source_attempts),
    }
