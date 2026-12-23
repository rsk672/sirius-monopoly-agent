from datetime import datetime
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from engine import UINT32
from ml.dataset import generator as gen
from ml.dataset.generator import (
    GenerationConfig,
    PositionSlot,
    SEED_BLOCK,
    generate_dataset,
    parse_until,
)
from ml.dataset.stats import load_records


def make_config(**overrides):
    values = dict(
        positions=2,
        player_counts=(2,),
        continuations=1,
        max_completed_round=0,
        base_seed=7,
        workers=1,
        include_snapshot=False,
    )
    values.update(overrides)
    return GenerationConfig(**values)


def make_record(slot_obj, config):
    return {
        "position_id": slot_obj.position_id,
        "source_game_id": f"src-{slot_obj.position_id}-g000",
        "source_seed": gen._source_seed(config, slot_obj, 0),
        "source_game_attempts": 1,
        "player_count": slot_obj.player_count,
        "active_player_count": slot_obj.player_count,
        "completed_rounds": slot_obj.completed_round,
        "players": [],
        "total_continuations": 1,
        "attempted_continuations": 1,
        "discarded_draws": 0,
        "continuations": [],
    }


def seed_index(record, base_seed):
    diff = (record["source_seed"] - base_seed) & UINT32
    return diff // SEED_BLOCK


class AppendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name) / "dataset.jsonl"
        self.config = make_config(positions=2)

    def test_add_appends_new_positions_with_fresh_seed_blocks(self):
        with patch.object(gen, "generate_position_record",
                          side_effect=make_record):
            first = generate_dataset(self.config, self.output)
        self.assertEqual(first["generated"], 2)
        prefix = self.output.read_bytes()

        with patch.object(gen, "generate_position_record",
                          side_effect=make_record):
            added = generate_dataset(self.config, self.output, add=2)
        self.assertEqual(added["generated"], 2)
        self.assertEqual(added["skipped_existing"], 2)
        self.assertEqual(added["pending_total"], 2)
        self.assertEqual(added["pending_remaining"], 0)
        self.assertEqual(added["positions_total"], 4)
        self.assertEqual(added["added_requested"], 2)
        self.assertTrue(self.output.read_bytes().startswith(prefix))

        records = load_records(self.output)
        self.assertEqual([r["position_id"] for r in records],
                         [f"n2-r000-{i:02d}" for i in range(4)])
        self.assertEqual(
            [seed_index(r, self.config.base_seed) for r in records],
            [0, 1, 2, 3],
        )

        with patch.object(gen, "generate_position_record",
                          side_effect=make_record):
            another = generate_dataset(self.config, self.output, add=1)
        self.assertEqual(another["generated"], 1)
        self.assertEqual(another["positions_total"], 5)
        records = load_records(self.output)
        self.assertEqual([r["position_id"] for r in records],
                         [f"n2-r000-{i:02d}" for i in range(5)])
        self.assertEqual(
            len({seed_index(r, self.config.base_seed) for r in records}), 5,
        )

    def test_add_avoids_existing_seed_block_even_with_reassigned_index(self):
        self.output.parent.mkdir(parents=True, exist_ok=True)
        old_slot = PositionSlot(7, "n2-r000-00", 2, 0)
        old = make_record(old_slot, self.config)
        self.output.write_text(
            json.dumps(old) + "\n", encoding="utf-8",
        )
        with patch.object(gen, "generate_position_record",
                          side_effect=make_record):
            summary = generate_dataset(self.config, self.output, add=2)
        self.assertEqual(summary["generated"], 2)
        records = load_records(self.output)
        indices = [seed_index(r, self.config.base_seed) for r in records]
        self.assertEqual(len(indices), 3)
        self.assertEqual(len(set(indices)), 3)
        self.assertIn(7, indices)
        self.assertEqual([r["position_id"] for r in records[1:]],
                         ["n2-r000-01", "n2-r000-02"])

    def test_add_rejects_existing_dataset_with_different_seed(self):
        old = make_record(PositionSlot(0, "n2-r000-00", 2, 0), self.config)
        self.output.write_text(json.dumps(old) + "\n", encoding="utf-8")
        other = make_config(positions=2, base_seed=8)
        with patch.object(gen, "generate_position_record",
                          side_effect=make_record):
            with self.assertRaises(ValueError):
                generate_dataset(other, self.output, add=1)

    def test_add_requires_resume_and_valid_count(self):
        with self.assertRaises(ValueError):
            generate_dataset(self.config, self.output, resume=False, add=1)
        with self.assertRaises(ValueError):
            generate_dataset(self.config, self.output, add=-1)


class IncreasedTargetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name) / "dataset.jsonl"

    def test_increasing_positions_appends_safely_without_seed_overlap(self):
        base = make_config(
            positions=30, player_counts=(2, 3, 4),
            max_completed_round=199, base_seed=424242,
        )
        larger = make_config(
            positions=40, player_counts=(2, 3, 4),
            max_completed_round=199, base_seed=424242,
        )
        with patch.object(gen, "generate_position_record",
                          side_effect=make_record):
            first = generate_dataset(base, self.output)
        self.assertEqual(first["generated"], 30)
        prefix = self.output.read_bytes()

        with patch.object(gen, "generate_position_record",
                          side_effect=make_record):
            second = generate_dataset(larger, self.output)
        self.assertEqual(second["generated"], 10)
        self.assertEqual(second["positions_total"], 40)
        self.assertEqual(second["pending_remaining"], 0)
        self.assertTrue(self.output.read_bytes().startswith(prefix))
        records = load_records(self.output)
        self.assertEqual(len(records), 40)
        self.assertEqual(len({r["position_id"] for r in records}), 40)
        indices = [seed_index(r, larger.base_seed) for r in records]
        self.assertEqual(len(set(indices)), 40)

    def test_deadline_partial_target_resumes_without_overshooting(self):
        config = make_config(positions=4)
        clock = [0.0]

        def fake_generate(slot_obj, config_obj):
            record = make_record(slot_obj, config_obj)
            clock[0] += 1.0
            return record

        with patch.object(gen, "generate_position_record",
                          side_effect=fake_generate):
            partial = generate_dataset(
                config, self.output, deadline=2.0, clock=lambda: clock[0],
            )
        self.assertEqual(partial["generated"], 2)
        self.assertTrue(partial["stopped_by_deadline"])

        with patch.object(gen, "generate_position_record",
                          side_effect=make_record):
            resumed = generate_dataset(config, self.output)
        self.assertEqual(resumed["generated"], 2)
        self.assertEqual(resumed["positions_total"], 4)
        self.assertEqual(len(load_records(self.output)), 4)

        with patch.object(gen, "generate_position_record",
                          side_effect=make_record):
            complete = generate_dataset(config, self.output)
        self.assertEqual(complete["generated"], 0)
        self.assertEqual(len(load_records(self.output)), 4)


class DeadlineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.output = Path(self.tmp.name) / "dataset.jsonl"

    def test_serial_deadline_stops_between_positions_and_resume_continues(self):
        config = make_config(positions=4)
        clock = [0.0]

        def fake_generate(slot_obj, config_obj):
            record = make_record(slot_obj, config_obj)
            clock[0] += 1.0
            return record

        with patch.object(gen, "generate_position_record",
                          side_effect=fake_generate):
            summary = generate_dataset(
                config, self.output, deadline=2.0, clock=lambda: clock[0],
            )
        self.assertEqual(summary["generated"], 2)
        self.assertTrue(summary["stopped_by_deadline"])
        self.assertEqual(summary["pending_total"], 4)
        self.assertEqual(summary["pending_remaining"], 2)
        self.assertEqual(len(load_records(self.output)), 2)

        with patch.object(gen, "generate_position_record",
                          side_effect=make_record):
            resumed = generate_dataset(config, self.output)
        self.assertEqual(resumed["generated"], 2)
        self.assertEqual(resumed["skipped_existing"], 2)
        self.assertFalse(resumed["stopped_by_deadline"])
        self.assertEqual(resumed["pending_remaining"], 0)
        self.assertEqual(len(load_records(self.output)), 4)

    def test_expired_deadline_generates_nothing(self):
        called = []
        with patch.object(gen, "generate_position_record",
                          side_effect=lambda *args: called.append(args)):
            summary = generate_dataset(
                make_config(positions=2), self.output,
                deadline=1.0, clock=lambda: 2.0,
            )
        self.assertEqual(summary["generated"], 0)
        self.assertTrue(summary["stopped_by_deadline"])
        self.assertEqual(summary["pending_remaining"], 2)
        self.assertEqual(called, [])
        self.assertFalse(self.output.exists())

    def test_parallel_deadline_does_not_submit_after_limit(self):
        class FakeFuture:
            def __init__(self, value):
                self.value = value

            def result(self):
                return self.value

            def cancel(self):
                # Обёртка синхронная: задача уже выполняется/готова.
                return False

        class FakePool:
            def __init__(self, max_workers):
                self.max_workers = max_workers
                self.closed = False

            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                self.closed = True
                return False

            def submit(self, function, *args):
                return FakeFuture(function(*args))

        def fake_wait(tasks, **kwargs):
            return set(tasks), set()

        clock = [0.0]

        def fake_generate(slot_obj, config_obj):
            record = make_record(slot_obj, config_obj)
            clock[0] += 1.0
            return record

        config = make_config(positions=4, workers=2)
        with patch.object(gen, "ProcessPoolExecutor", FakePool), \
                patch.object(gen, "wait", side_effect=fake_wait), \
                patch.object(gen, "generate_position_record",
                             side_effect=fake_generate):
            summary = generate_dataset(
                config, self.output, deadline=1.5, clock=lambda: clock[0],
            )
        self.assertEqual(summary["generated"], 2)
        self.assertTrue(summary["stopped_by_deadline"])
        self.assertEqual(summary["pending_remaining"], 2)
        self.assertEqual(len(load_records(self.output)), 2)

    def test_parse_until_supports_time_and_iso_and_rejects_past(self):
        now = datetime(2026, 12, 22, 12, 0)
        self.assertEqual(
            parse_until("14:30", now=now),
            datetime(2026, 12, 22, 14, 30),
        )
        self.assertEqual(
            parse_until("2026-12-23 09:15", now=now),
            datetime(2026, 12, 23, 9, 15),
        )
        for value in ("11:59", "2026-12-22 12:00", "", "not-a-time"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_until(value, now=now)


class CliTests(unittest.TestCase):
    def test_cli_passes_add_to_generator(self):
        with patch.object(gen, "generate_dataset", return_value={}) as mocked:
            with patch("sys.stdout", new=io.StringIO()):
                code = gen.main(["--add", "5", "--workers", "3"])
        self.assertEqual(code, 0)
        args, kwargs = mocked.call_args
        config = args[0]
        self.assertEqual(kwargs["add"], 5)
        self.assertEqual(config.workers, 3)
        self.assertIsNone(kwargs["deadline"])

    def test_cli_rejects_add_with_restart(self):
        with self.assertRaises(SystemExit) as caught:
            with patch("sys.stderr", new=io.StringIO()):
                gen.main(["--add", "1", "--restart"])
        self.assertEqual(caught.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
