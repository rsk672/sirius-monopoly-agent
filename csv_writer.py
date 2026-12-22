"""Атомарная запись CSV с повторами для Windows."""
import csv
import os
from pathlib import Path
import tempfile
import time


def write_csv(path, columns, rows):
    """Атомарно записывает CSV, чтобы обрыв не оставил половину файла."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(5):
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="", dir=path.parent,
                                         prefix=f".{path.name}.", suffix=".tmp", delete=False) as file:
            writer = csv.DictWriter(file, fieldnames=columns)
            writer.writeheader()
            writer.writerows(rows)
            temp_name = file.name
        try:
            os.replace(temp_name, path)
            return
        except PermissionError:
            # На Windows файл может быть кратковременно занят антивирусом/индексатором.
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            if attempt == 4:
                raise
            time.sleep(0.1 * (attempt + 1))
