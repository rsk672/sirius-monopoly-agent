import base64
import json
import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bots.bots import BotConfig
from engine import Game, UINT32
from ml import dataset as dataset_pkg
from ml.dataset import generator as gen
from ml.dataset.generator import (
    ATTEMPTS_PER_KIND,
    ENGINE_VERSION,
    MAX_SLOTS,
    SEED_BLOCK,
    GenerationConfig,
    PositionSlot,
    build_slots,
    generate_dataset,
    generate_position_record,
    snapshot_from_record,
)
from ml.dataset.stats import dataset_stats, load_records
from ml.features import FEATURE_COUNT, FEATURE_SCHEMA_VERSION
from ml.snapshot import capture_game, state_fingerprint


def make_snapshot(n=2, out_ids=()):
    players = [
        BotConfig(f"Бот {seat + 1}", "experienced", {}).create(seat, 123)
        for seat in range(n)
    ]
    game = Game(players, seed=123, record=False)
    for player_id in out_ids:
        game.players[player_id].out = True
    return capture_game(game)


def slot(n=2, completed_round=0, index=0, position_id=None):
    if position_id is None:
        position_id = f"n{n}-r{completed_round:03d}-00"
    return PositionSlot(index, position_id, n, completed_round)


def fast_config(**overrides):
    values = dict(
        positions=1,
        player_counts=(2,),
        continuations=1,
        max_completed_round=0,
        base_seed=7,
        workers=1,
        include_snapshot=True,
    )
    values.update(overrides)
    return GenerationConfig(**values)


def fake_record(slot_obj, marker=None):
    n = slot_obj.player_count
    return {
        "position_id": slot_obj.position_id,
        "source_game_id": f"src-{slot_obj.position_id}-g000",
        "source_seed": 100 + slot_obj.index,
        "source_game_attempts": 1,
        "player_count": n,
        "active_player_count": n,
        "completed_rounds": slot_obj.completed_round,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "engine_version": ENGINE_VERSION,
        "players": [
            {"id": i, "active": True, "features": [float(i)] * 23, "wins": 0}
            for i in range(n)
        ],
        "total_continuations": 1,
        "attempted_continuations": 1,
        "discarded_draws": 0,
        "continuations": [
            {"id": f"{slot_obj.position_id}-c000", "seed": 900,
             "winner_id": 0},
        ],
        "marker": marker,
    }


class SlotPlanTests(unittest.TestCase):
    def test_slots_cover_rounds_and_split_players_evenly(self):
        config = GenerationConfig(
            positions=24, player_counts=(2, 3, 4), continuations=1,
            max_completed_round=3,
        )
        slots = build_slots(config)
        self.assertEqual(len(slots), 24)
        self.assertEqual(len({s.position_id for s in slots}), 24)
        self.assertEqual([s.index for s in slots], list(range(24)))

        players = {n: 0 for n in (2, 3, 4)}
        rounds = {r: 0 for r in range(4)}
        for item in slots:
            players[item.player_count] += 1
            rounds[item.completed_round] += 1
        self.assertEqual(players, {2: 8, 3: 8, 4: 8})
        self.assertEqual(rounds, {0: 6, 1: 6, 2: 6, 3: 6})

    def test_default_plan_has_10000_slots_and_all_rounds(self):
        config = GenerationConfig()
        self.assertEqual(config.positions, 10000)
        self.assertEqual(config.continuations, 200)
        self.assertGreaterEqual(MAX_SLOTS, 10000)
        slots = build_slots(config)
        self.assertEqual(len(slots), 10000)
        self.assertEqual(len({s.position_id for s in slots}), 10000)
        by_players = {n: 0 for n in (2, 3, 4)}
        by_rounds = {r: 0 for r in range(200)}
        for item in slots:
            by_players[item.player_count] += 1
            by_rounds[item.completed_round] += 1
        self.assertEqual(by_players, {2: 3334, 3: 3333, 4: 3333})
        self.assertEqual(set(by_rounds), set(range(200)))
        # Равномерное стратифицированное распределение: 50 в среднем на круг.
        self.assertGreaterEqual(min(by_rounds.values()), 48)
        self.assertLessEqual(max(by_rounds.values()), 51)

    def test_slots_are_deterministic(self):
        config = GenerationConfig(
            positions=7, player_counts=(2, 3, 4), continuations=1,
            max_completed_round=4, base_seed=42,
        )
        first = build_slots(config)
        second = build_slots(config)
        self.assertEqual(first, second)

    def test_config_validation(self):
        bad_configs = [
            dict(positions=-1),
            dict(player_counts=()),
            dict(player_counts=(1,)),
            dict(player_counts=(2, 2)),
            dict(continuations=0),
            dict(max_completed_round=200),
            dict(max_completed_round=-1),
            dict(base_seed=UINT32 + 1),
            dict(workers=0),
            dict(positions=MAX_SLOTS + 1),
        ]
        for overrides in bad_configs:
            with self.subTest(overrides=overrides):
                with self.assertRaises(ValueError):
                    build_slots(fast_config(**overrides))

    def test_seed_blocks_do_not_overlap(self):
        config = fast_config(base_seed=UINT32 - 5)
        slot_a = slot(index=0)
        slot_b = slot(index=1)
        seeds = {
            gen._source_seed(config, slot_a, 0),
            gen._continuation_seed(config, slot_a, 0),
            gen._source_seed(config, slot_b, 0),
            gen._continuation_seed(config, slot_b, 0),
        }
        self.assertEqual(len(seeds), 4)
        self.assertEqual(
            gen._continuation_seed(config, slot_a, 0),
            gen._source_seed(config, slot_a, ATTEMPTS_PER_KIND - 1) + 1
            if gen._source_seed(config, slot_a, 0) + ATTEMPTS_PER_KIND - 1 <= UINT32
            else gen._continuation_seed(config, slot_a, 0),
        )
        self.assertEqual(SEED_BLOCK, 2 * ATTEMPTS_PER_KIND)


class SourcePositionTests(unittest.TestCase):
    def test_positions_share_only_the_result_of_their_game(self):
        from ml.collect_games import collect

        rows = collect(730000)
        self.assertTrue(rows)
        self.assertEqual(rows, collect(730000))
        self.assertEqual(len({r["source_game_id"] for r in rows}), 1)
        self.assertEqual(len({r["position_id"] for r in rows}), len(rows))
        winners = set()
        for row in rows:
            self.assertEqual(sum(p["wins"] for p in row["players"]), 1)
            winners.update(p["id"] for p in row["players"] if p["wins"])
        self.assertEqual(len(winners), 1)

    def test_capture_starts_at_clean_turn_boundary_and_is_reproducible(self):
        config = fast_config(
            positions=1, player_counts=(2,), base_seed=500,
        )
        item = slot(n=2, completed_round=0, index=0)
        first, seed_first = gen.find_source_position(item, config, 0)
        second, seed_second = gen.find_source_position(item, config, 0)
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertEqual(seed_first, seed_second)
        self.assertEqual(state_fingerprint(first.game),
                         state_fingerprint(second.game))
        game = first.game
        self.assertEqual(game.phase, "roll")
        self.assertEqual(game.doubles, 0)
        self.assertEqual(game.round - 1, 0)
        self.assertFalse(game.players[game.active].out)
        self.assertEqual(first.meta["completed_rounds"], 0)
        self.assertEqual(first.meta["source_seed"], seed_first)
        self.assertEqual(first.meta["position_id"], item.position_id)

    def test_capture_at_requested_later_round(self):
        config = fast_config(
            positions=1, player_counts=(2,), max_completed_round=1,
            base_seed=501,
        )
        item = slot(n=2, completed_round=1, index=0)
        snapshot, source_seed = gen.find_source_position(item, config, 0)
        self.assertIsNotNone(snapshot)
        self.assertEqual(source_seed, gen._source_seed(config, item, 0))
        self.assertEqual(snapshot.game.round - 1, 1)
        self.assertEqual(snapshot.game.phase, "roll")
        self.assertEqual(snapshot.game.doubles, 0)
        self.assertFalse(snapshot.game.players[snapshot.game.active].out)

    def test_game_finished_before_target_is_rejected(self):
        # Для seed=2001 партия на 2 игроков заканчивается раньше 199 кругов.
        config = fast_config(
            positions=1, player_counts=(2,), base_seed=2001,
        )
        item = slot(n=2, completed_round=199, index=0)
        snapshot, source_seed = gen.find_source_position(item, config, 0)
        self.assertIsNone(snapshot)
        self.assertEqual(source_seed, 2001)

    def test_generate_retries_new_source_game_seed(self):
        snapshot = make_snapshot()
        item = slot()
        config = fast_config(continuations=1)
        calls = []

        def fake_find(slot_obj, config_obj, attempt):
            calls.append(attempt)
            if attempt == 0:
                return None, 111
            return snapshot, 222

        with patch.object(gen, "find_source_position", side_effect=fake_find), \
                patch.object(gen, "feature_vector",
                             side_effect=lambda game, player:
                             (player.id,) * FEATURE_COUNT), \
                patch.object(gen, "play_continuation", return_value=(0,)):
            record = generate_position_record(item, config)

        self.assertEqual(calls, [0, 1])
        self.assertEqual(record["source_seed"], 222)
        self.assertEqual(record["source_game_attempts"], 2)
        self.assertTrue(record["source_game_id"].endswith("-g001"))


class ContinuationTests(unittest.TestCase):
    def test_draws_are_discarded_until_valid_continuations_collected(self):
        snapshot = make_snapshot(n=3, out_ids=(2,))
        item = slot(n=3, index=0)
        config = fast_config(
            positions=1, player_counts=(3,), continuations=2,
        )
        outcomes = [
            (0, 1),       # ничья — отбросить
            (1,),         # победа игрока 1
            (0, 2),       # ничья — отбросить
            (0,),         # победа игрока 0
        ]
        with patch.object(gen, "find_source_position",
                          return_value=(snapshot, 333)), \
                patch.object(gen, "feature_vector",
                             side_effect=lambda game, player:
                             (player.id,) * FEATURE_COUNT), \
                patch.object(gen, "play_continuation",
                             side_effect=outcomes) as play_mock:
            record = generate_position_record(item, config)

        self.assertEqual(play_mock.call_count, 4)
        self.assertEqual(record["total_continuations"], 2)
        self.assertEqual(record["attempted_continuations"], 4)
        self.assertEqual(record["discarded_draws"], 2)
        self.assertEqual(record["active_player_count"], 2)
        self.assertEqual(record["player_count"], 3)

        players = {p["id"]: p for p in record["players"]}
        self.assertEqual(players[0]["wins"], 1)
        self.assertEqual(players[1]["wins"], 1)
        self.assertEqual(players[2]["wins"], 0)
        self.assertTrue(players[0]["active"])
        self.assertTrue(players[1]["active"])
        self.assertFalse(players[2]["active"])
        self.assertIsNone(players[2]["features"])
        self.assertEqual(players[0]["features"], [0] * FEATURE_COUNT)
        self.assertEqual(players[1]["features"], [1] * FEATURE_COUNT)
        self.assertNotIn(2, {p["id"] for p in record["players"]
                             if p["features"] is not None})

        self.assertEqual(len(record["continuations"]), 2)
        self.assertEqual(record["continuations"][0]["winner_id"], 1)
        self.assertEqual(record["continuations"][1]["winner_id"], 0)
        self.assertEqual(
            [c["id"] for c in record["continuations"]],
            [f"{item.position_id}-c000", f"{item.position_id}-c001"],
        )
        self.assertEqual(
            [c["seed"] for c in record["continuations"]],
            [gen._continuation_seed(config, item, 1),
             gen._continuation_seed(config, item, 3)],
        )
        self.assertEqual(len(set(c["seed"] for c in record["continuations"])), 2)

        # Снимок сохраняется и восстанавливается в исходное состояние.
        self.assertIn("snapshot_b64", record)
        restored = snapshot_from_record(record)
        self.assertEqual(state_fingerprint(restored),
                         state_fingerprint(snapshot.game))
        self.assertTrue(restored.players[2].out)

    def test_snapshot_can_be_disabled(self):
        snapshot = make_snapshot()
        item = slot()
        config = fast_config(include_snapshot=False)
        with patch.object(gen, "find_source_position",
                          return_value=(snapshot, 444)), \
                patch.object(gen, "feature_vector",
                             return_value=(0,) * FEATURE_COUNT), \
                patch.object(gen, "play_continuation", return_value=(0,)):
            record = generate_position_record(item, config)
        self.assertNotIn("snapshot_b64", record)
        with self.assertRaises(KeyError):
            snapshot_from_record(record)


class RealContinuationIntegrationTests(unittest.TestCase):
    def test_real_position_record_contains_features_and_valid_winner(self):
        item = slot(n=2, completed_round=0, index=0)
        config = fast_config(
            positions=1, player_counts=(2,), continuations=1,
            max_completed_round=0, base_seed=700, include_snapshot=True,
        )
        record = generate_position_record(item, config)

        self.assertEqual(record["position_id"], item.position_id)
        self.assertEqual(record["completed_rounds"], 0)
        self.assertEqual(record["player_count"], 2)
        self.assertEqual(record["active_player_count"], 2)
        self.assertEqual(record["feature_schema_version"],
                         FEATURE_SCHEMA_VERSION)
        self.assertEqual(record["engine_version"], ENGINE_VERSION)
        self.assertEqual(record["source_seed"],
                         gen._source_seed(config, item, 0))
        self.assertEqual(record["total_continuations"], 1)
        self.assertGreaterEqual(record["attempted_continuations"], 1)
        self.assertEqual(
            record["discarded_draws"],
            record["attempted_continuations"] - 1,
        )
        self.assertEqual(sum(p["wins"] for p in record["players"]), 1)
        self.assertEqual(len(record["continuations"]), 1)
        continuation = record["continuations"][0]
        self.assertEqual(continuation["seed"],
                         gen._continuation_seed(config, item, 0))
        self.assertIn(continuation["winner_id"],
                      [p["id"] for p in record["players"] if p["active"]])

        active = [p for p in record["players"] if p["active"]]
        self.assertEqual(len(active), 2)
        for player in active:
            self.assertEqual(len(player["features"]), FEATURE_COUNT)
            self.assertTrue(all(math.isfinite(value)
                                for value in player["features"]))

        restored = snapshot_from_record(record)
        self.assertEqual(restored.phase, "roll")
        self.assertEqual(restored.doubles, 0)
        self.assertEqual(restored.round - 1, 0)
        # Полный вектор, пересчитанный по восстановленному снимку, совпадает.
        from ml.features import feature_vector
        player0 = restored.players[0]
        self.assertEqual(list(feature_vector(restored, player0)),
                         active[0]["features"])


class PersistenceAndResumeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)
        self.output = self.tmp_path / "nested" / "dataset.jsonl"

    def test_generate_writes_jsonl_and_resume_skips_existing(self):
        config2 = fast_config(
            positions=2, player_counts=(2,), max_completed_round=0,
        )
        calls = []

        def fake_generate(slot_obj, config_obj):
            calls.append(slot_obj.position_id)
            return fake_record(slot_obj)

        with patch.object(gen, "generate_position_record",
                          side_effect=fake_generate):
            first = generate_dataset(config2, self.output, resume=True)
            self.assertEqual(first["generated"], 2)
            self.assertEqual(first["skipped_existing"], 0)
            self.assertEqual(len(calls), 2)

            second = generate_dataset(config2, self.output, resume=True)
            self.assertEqual(second["generated"], 0)
            self.assertEqual(second["skipped_existing"], 2)
            self.assertEqual(len(calls), 2)

            config3 = fast_config(
                positions=3, player_counts=(2,), max_completed_round=0,
            )
            third = generate_dataset(config3, self.output, resume=True)
            self.assertEqual(third["generated"], 1)
            self.assertEqual(third["skipped_existing"], 2)
            self.assertEqual(len(calls), 3)

        records = load_records(self.output)
        self.assertEqual([r["position_id"] for r in records],
                         ["n2-r000-00", "n2-r000-01", "n2-r000-02"])
        self.assertEqual(len(records), 3)

    def test_progress_callback_called_per_written_record(self):
        config = fast_config(positions=2, max_completed_round=0)
        progress = []
        with patch.object(gen, "generate_position_record",
                          side_effect=lambda slot_obj, config_obj:
                          fake_record(slot_obj)):
            summary = generate_dataset(
                config, self.output, resume=False,
                progress=lambda done, total: progress.append((done, total)),
            )
        self.assertEqual(summary["generated"], 2)
        self.assertEqual(progress, [(1, 2), (2, 2)])

    def test_failure_keeps_already_written_records_and_resumes(self):
        config = fast_config(positions=2, max_completed_round=0)
        calls = []

        def fail_on_second(slot_obj, config_obj):
            calls.append(slot_obj.position_id)
            if len(calls) == 2:
                raise RuntimeError("аварийное завершение")
            return fake_record(slot_obj)

        with patch.object(gen, "generate_position_record",
                          side_effect=fail_on_second):
            with self.assertRaises(RuntimeError):
                generate_dataset(config, self.output, resume=False)
        records = load_records(self.output)
        self.assertEqual([r["position_id"] for r in records],
                         ["n2-r000-00"])

        resumed_calls = []

        def recover(slot_obj, config_obj):
            resumed_calls.append(slot_obj.position_id)
            return fake_record(slot_obj)

        with patch.object(gen, "generate_position_record",
                          side_effect=recover):
            summary = generate_dataset(config, self.output, resume=True)
        self.assertEqual(summary["generated"], 1)
        self.assertEqual(summary["skipped_existing"], 1)
        self.assertEqual(resumed_calls, ["n2-r000-01"])
        records = load_records(self.output)
        self.assertEqual([r["position_id"] for r in records],
                         ["n2-r000-00", "n2-r000-01"])

    def test_parallel_branch_uses_process_pool_and_resume(self):
        class SyncFuture:
            def __init__(self, value):
                self.value = value
                self.cancelled = False

            def result(self):
                return self.value

            def cancel(self):
                self.cancelled = True
                return True

        class SyncPool:
            instances = []

            def __init__(self, max_workers):
                self.max_workers = max_workers
                self.submitted = 0
                self.closed = False
                SyncPool.instances.append(self)

            def __enter__(self):
                return self

            def __exit__(self, *exc_info):
                self.closed = True
                return False

            def submit(self, function, *args):
                self.submitted += 1
                return SyncFuture(function(*args))

        def run_inline(tasks, **kwargs):
            return set(tasks), set()

        config = fast_config(
            positions=3, player_counts=(2,), max_completed_round=0,
            workers=2,
        )
        progress = []
        with patch.object(gen, "ProcessPoolExecutor", SyncPool), \
                patch.object(gen, "wait", side_effect=run_inline), \
                patch.object(gen, "generate_position_record",
                             side_effect=lambda slot_obj, config_obj:
                             fake_record(slot_obj)):
            summary = generate_dataset(
                config, self.output, resume=True,
                progress=lambda done, total: progress.append((done, total)),
            )
            self.assertEqual(summary["generated"], 3)
            self.assertEqual(summary["pending_total"], 3)
            self.assertEqual(progress, [(1, 3), (2, 3), (3, 3)])
            self.assertEqual(len(SyncPool.instances), 1)
            pool = SyncPool.instances[0]
            self.assertEqual(pool.max_workers, 2)
            self.assertEqual(pool.submitted, 3)
            self.assertTrue(pool.closed)

            resumed = generate_dataset(config, self.output, resume=True)
            self.assertEqual(resumed["generated"], 0)
            self.assertEqual(resumed["skipped_existing"], 3)

        records = load_records(self.output)
        self.assertEqual({r["position_id"] for r in records},
                         {"n2-r000-00", "n2-r000-01", "n2-r000-02"})

    def test_truncated_trailing_line_is_repaired_on_resume(self):
        self.output.parent.mkdir(parents=True, exist_ok=True)
        first = fake_record(slot(n=2, completed_round=0, index=0))
        content = (json.dumps(first, ensure_ascii=False) + "\n"
                   + '{"position_id": "n2-r000-01", "broken"')
        self.output.write_text(content, encoding="utf-8")

        config = fast_config(positions=2, max_completed_round=0)
        with patch.object(gen, "generate_position_record",
                          side_effect=lambda slot_obj, config_obj:
                          fake_record(slot_obj)) as mocked:
            summary = generate_dataset(config, self.output, resume=True)
        self.assertEqual(summary["skipped_existing"], 1)
        self.assertEqual(summary["generated"], 1)
        records = load_records(self.output)
        self.assertEqual([r["position_id"] for r in records],
                         ["n2-r000-00", "n2-r000-01"])
        self.assertEqual(mocked.call_count, 1)

    def test_restart_truncates_old_dataset(self):
        config = fast_config(positions=1, max_completed_round=0)
        with patch.object(gen, "generate_position_record",
                          side_effect=lambda slot_obj, config_obj:
                          fake_record(slot_obj)):
            generate_dataset(config, self.output, resume=False)
        self.output.write_text(self.output.read_text(
            encoding="utf-8") + "garbage\n", encoding="utf-8")
        with patch.object(gen, "generate_position_record",
                          side_effect=lambda slot_obj, config_obj:
                          fake_record(slot_obj)):
            summary = generate_dataset(config, self.output, resume=False)
        self.assertEqual(summary["generated"], 1)
        records = load_records(self.output)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["position_id"], "n2-r000-00")


class DatasetStatsTests(unittest.TestCase):
    def test_stats_and_load_records(self):
        records = [
            fake_record(slot(n=2, completed_round=0, index=0), marker="a"),
            fake_record(slot(n=4, completed_round=3, index=1), marker="b"),
        ]
        records[1]["active_player_count"] = 3
        records[1]["total_continuations"] = 5
        records[1]["attempted_continuations"] = 7
        records[1]["discarded_draws"] = 2
        records[1]["source_game_attempts"] = 3
        records[0]["snapshot_b64"] = base64.b64encode(b"snap").decode("ascii")

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data.jsonl"
            with path.open("w", encoding="utf-8") as file:
                for record in records:
                    file.write(json.dumps(record, ensure_ascii=False) + "\n")
                file.write("\n")
            loaded = load_records(path)

        stats = dataset_stats(loaded)
        self.assertEqual(stats["positions"], 2)
        self.assertEqual(stats["player_counts"], {2: 1, 4: 1})
        self.assertEqual(stats["active_player_counts"], {2: 1, 3: 1})
        self.assertEqual(stats["rounds_min"], 0)
        self.assertEqual(stats["rounds_max"], 3)
        self.assertEqual(stats["completed_rounds"], {0: 1, 3: 1})
        self.assertEqual(stats["total_continuations"], 6)
        self.assertEqual(stats["attempted_continuations"], 8)
        self.assertEqual(stats["discarded_draws"], 2)
        self.assertEqual(stats["positions_with_snapshot"], 1)
        self.assertEqual(stats["source_game_attempts"], 4)
        self.assertEqual(stats["positions_requiring_source_retry"], 1)

    def test_package_exports(self):
        for name in ("GenerationConfig", "build_slots", "generate_dataset",
                     "generate_position_record", "dataset_stats",
                     "load_records"):
            self.assertTrue(hasattr(dataset_pkg, name), name)


if __name__ == "__main__":
    unittest.main()
