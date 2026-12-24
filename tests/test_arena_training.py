"""Проверки сбора данных и обучения. Тест полного цикла требует requirements-arena.txt."""

import csv
import importlib.util
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from bots.arena.bench import play
from bots.arena.data import simulate
from bots.arena.report import load
from bots.arena.value import NAMES


class TestArenaTraining(unittest.TestCase):
    def test_dataset_reproducible(self):
        row = simulate(1400001)
        self.assertEqual(row, simulate(1400001))
        seed, players, snapshots, offers, winners = row
        self.assertEqual(seed, 1400001)
        self.assertEqual(len(players), 4)
        self.assertTrue(snapshots)
        self.assertTrue(winners)
        self.assertTrue(offers)

    def test_report_rejects_mismatched_games(self):
        with TemporaryDirectory() as folder:
            for name, seed in [("arena", 12), ("cem", 13)]:
                with (Path(folder) / f"{name}.csv").open("w", newline="") as out:
                    writer = csv.writer(out)
                    writer.writerow(["pool", "seed", "seat", "lineup"])
                    writer.writerow(["A", seed, 0, "arena math hunter experienced"])
            with self.assertRaises(ValueError):
                load(Path(folder))

    @unittest.skipUnless(
        importlib.util.find_spec("numpy") and importlib.util.find_spec("scipy"),
        "Для обучения нужны зависимости из requirements-arena.txt",
    )
    def test_train_and_play(self):
        with TemporaryDirectory() as folder:
            out = Path(folder) / "smoke"
            subprocess.run(
                [sys.executable, "-m", "bots.arena.learn", str(out), "--quick", "--workers", "2"],
                cwd=Path(__file__).resolve().parents[1],
                stdout=subprocess.DEVNULL,
                check=True,
                timeout=180,
            )
            path = out / "final.json"
            model = json.loads(path.read_text())
            self.assertEqual(model["data"]["train_games"], 64)
            self.assertEqual(set(model["weights"]), set(NAMES))
            self.assertIn("purchase_delta", model)
            result = play(("A", 7300000, "arena", {"model_path": path}))
            self.assertIn(result["place"], (1, 2, 3, 4))
