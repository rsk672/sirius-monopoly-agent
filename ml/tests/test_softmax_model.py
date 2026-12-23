import contextlib
import io
import json
import math
from pathlib import Path
import tempfile
import unittest

from ml.features import FEATURE_COUNT, FEATURE_SCHEMA_VERSION, FEATURE_NAMES
from ml.model import (
    MODEL_FORMAT_VERSION,
    MODEL_TYPE,
    SoftmaxModel,
    softmax,
)
from ml.train_softmax import (
    compute_normalization,
    evaluate_records,
    fit_softmax,
    main,
    split_records,
    train_model,
)


def vector(first=0.0, **overrides):
    values = [0.0] * FEATURE_COUNT
    values[0] = first
    for name, value in overrides.items():
        values[FEATURE_NAMES.index(name)] = value
    return values


def make_record(
    source_id,
    features_and_wins,
    *,
    position_id=None,
    inactive=(),
    schema_version=FEATURE_SCHEMA_VERSION,
):
    players = []
    active_count = 0
    total = 0
    for index, (features, wins) in enumerate(features_and_wins):
        total += wins
        active_count += 1
        players.append({
            "id": index,
            "active": True,
            "features": list(features),
            "wins": wins,
        })
    next_id = len(players)
    for wins in inactive:
        players.append({
            "id": next_id,
            "active": False,
            "features": None,
            "wins": wins,
        })
        next_id += 1
    return {
        "position_id": position_id or f"pos-{source_id}",
        "source_game_id": source_id,
        "player_count": len(players),
        "active_player_count": active_count,
        "feature_schema_version": schema_version,
        "total_continuations": total,
        "players": players,
    }


def sample_model():
    weights = [0.0] * FEATURE_COUNT
    weights[0] = 0.7
    weights[1] = -1.1
    weights[2] = 0.25
    mean = [0.5] * FEATURE_COUNT
    std = [2.0] * FEATURE_COUNT
    mean[1], std[1] = -1.0, 4.0
    return SoftmaxModel(
        weights=weights,
        mean=mean,
        std=std,
        metadata={"note": "test"},
    )


class SoftmaxFunctionTests(unittest.TestCase):
    def test_softmax_stable_normalized_and_shift_invariant(self):
        result = softmax([1000.0, 1000.5, 999.0])
        self.assertEqual(len(result), 3)
        self.assertTrue(all(math.isfinite(value) and value >= 0.0
                            for value in result))
        self.assertAlmostEqual(sum(result), 1.0, places=12)
        self.assertGreater(result[1], result[0])
        self.assertGreater(result[0], result[2])

        shifted = softmax([-100.0, -99.5, -101.0])
        self.assertAlmostEqual(shifted[1], result[1], places=15)
        self.assertEqual(softmax([]), ())

    def test_softmax_rejects_non_finite_scores(self):
        for scores in ([math.nan, 1.0], [math.inf, 0.0], [True, 1.0]):
            with self.subTest(scores=scores):
                with self.assertRaises(ValueError):
                    softmax(scores)


class SoftmaxModelTests(unittest.TestCase):
    def test_manual_two_player_probabilities_and_log_probabilities(self):
        model = sample_model()
        a = vector(2.0, cash=4.0)
        b = vector(-1.0, cash=2.0)
        probabilities = model.probabilities([a, b])
        log_probabilities = model.log_probabilities([a, b])

        normalized_a = model.normalize(a)
        normalized_b = model.normalize(b)
        score_a = sum(w * x for w, x in zip(model.weights, normalized_a))
        score_b = sum(w * x for w, x in zip(model.weights, normalized_b))
        peak = max(score_a, score_b)
        expected = softmax([score_a, score_b])
        self.assertEqual(len(probabilities), 2)
        self.assertAlmostEqual(probabilities[0], expected[0], places=14)
        self.assertAlmostEqual(probabilities[1], expected[1], places=14)
        self.assertAlmostEqual(sum(probabilities), 1.0, places=14)
        for probability, log_probability in zip(probabilities, log_probabilities):
            self.assertAlmostEqual(math.exp(log_probability), probability, places=14)
        self.assertEqual(model.linear_score(a), score_a)
        self.assertAlmostEqual(peak, max(score_a, score_b))

    def test_works_for_two_three_four_players_and_single_player(self):
        model = sample_model()
        players = [
            vector(1.0, cash=2.0),
            vector(-2.0, cash=5.0),
            vector(0.5, cash=-3.0),
            vector(3.0, cash=1.0),
        ]
        for count in (2, 3, 4):
            with self.subTest(count=count):
                probabilities = model.probabilities(players[:count])
                self.assertEqual(len(probabilities), count)
                self.assertTrue(all(math.isfinite(value) and value >= 0.0
                                    for value in probabilities))
                self.assertAlmostEqual(sum(probabilities), 1.0, places=14)
        self.assertEqual(model.probabilities([players[0]]), (1.0,))
        self.assertEqual(model.probabilities([]), ())

    def test_probabilities_do_not_depend_on_player_order(self):
        model = sample_model()
        players = [
            vector(4.0, cash=2.0),
            vector(-3.0, cash=7.0),
            vector(1.0, cash=-1.0),
            vector(0.25, cash=0.5),
        ]
        direct = model.probabilities(players)
        permutation = [2, 0, 3, 1]
        permuted = model.probabilities([players[index] for index in permutation])
        for new_index, old_index in enumerate(permutation):
            self.assertAlmostEqual(permuted[new_index], direct[old_index],
                                   places=15)

    def test_common_weights_and_no_common_offset_need(self):
        model = sample_model()
        players = [vector(1.0), vector(-1.0), vector(0.5)]
        scores = [model.linear_score(features) for features in players]
        direct = model.probabilities(players)
        # Общий свободный член для всех игроков сокращается в Softmax,
        # поэтому отдельный bias в модели не хранится.
        for offset in (-10.0, 3.5, 100.0):
            shifted = softmax([score + offset for score in scores])
            for left, right in zip(direct, shifted):
                self.assertAlmostEqual(left, right, places=14)

    def test_extreme_scores_stay_finite(self):
        weights = [0.0] * FEATURE_COUNT
        weights[0] = 500.0
        model = SoftmaxModel(
            weights=weights,
            mean=[0.0] * FEATURE_COUNT,
            std=[0.001] * FEATURE_COUNT,
        )
        probabilities = model.probabilities([
            vector(0.0),
            vector(0.000001),
            vector(-0.000001),
        ])
        self.assertTrue(all(math.isfinite(value) and value >= 0.0
                            for value in probabilities))
        self.assertAlmostEqual(sum(probabilities), 1.0, places=12)
        log_probabilities = model.log_probabilities([
            vector(0.0),
            vector(0.000001),
            vector(-0.000001),
        ])
        self.assertTrue(all(math.isfinite(value) for value in log_probabilities))

    def test_save_load_roundtrip_and_atomic_replacement(self):
        model = sample_model()
        model = SoftmaxModel(
            weights=model.weights,
            mean=model.mean,
            std=model.std,
            metadata={"nested": {"value": 1}, "list": [1, 2, 3]},
        )
        players = [vector(1.0), vector(-2.0), vector(0.5)]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "model.json"
            model.save(path)
            self.assertEqual([item.name for item in path.parent.iterdir()],
                             ["model.json"])
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(raw["model_type"], MODEL_TYPE)
            self.assertEqual(raw["format_version"], MODEL_FORMAT_VERSION)
            self.assertEqual(len(raw["weights"]), FEATURE_COUNT)
            self.assertEqual(raw["normalization"]["method"], "zscore")
            loaded = SoftmaxModel.load(path)
            self.assertEqual(loaded.weights, model.weights)
            self.assertEqual(loaded.mean, model.mean)
            self.assertEqual(loaded.std, model.std)
            self.assertEqual(loaded.metadata, model.metadata)
            self.assertEqual(loaded.probabilities(players),
                             model.probabilities(players))
            model.save(path)
            raw_after = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(raw_after, raw)

    def test_invalid_model_description_is_rejected(self):
        model = sample_model().to_dict()
        wrong_cases = []
        for mutate in (
            lambda data: data.update(model_type="other"),
            lambda data: data.update(format_version=999),
            lambda data: data.update(feature_schema_version=999),
            lambda data: data.update(feature_count=22),
            lambda data: data.update(feature_names=list(reversed(FEATURE_NAMES))),
            lambda data: data["normalization"].update(method="minmax"),
            lambda data: data["weights"].pop(),
            lambda data: data["weights"].__setitem__(0, math.nan),
            lambda data: data["normalization"]["std"].__setitem__(0, 0.0),
            lambda data: data["normalization"]["mean"].pop(),
        ):
            item = json.loads(json.dumps(model))
            mutate(item)
            wrong_cases.append(item)
        for wrong in wrong_cases:
            with self.subTest(wrong=wrong):
                with self.assertRaises((ValueError, TypeError)):
                    SoftmaxModel.from_dict(wrong)

    def test_invalid_constructor_and_input_vectors_are_rejected(self):
        model = sample_model()
        with self.assertRaises(ValueError):
            SoftmaxModel(
                weights=[0.0] * (FEATURE_COUNT - 1),
                mean=model.mean, std=model.std,
            )
        with self.assertRaises(ValueError):
            SoftmaxModel(
                weights=[math.inf] + [0.0] * (FEATURE_COUNT - 1),
                mean=model.mean, std=model.std,
            )
        with self.assertRaises(ValueError):
            SoftmaxModel(weights=model.weights, mean=model.mean, std=model.std,
                         metadata=[])
        with self.assertRaises(ValueError):
            model.probabilities([vector(math.nan)])
        with self.assertRaises(ValueError):
            model.probabilities([[0.0] * (FEATURE_COUNT - 1)])
        with self.assertRaises(ValueError):
            model.probabilities(["not a vector"])


class SplitTests(unittest.TestCase):
    def make_groups(self, group_count=10, per_group=2):
        records = []
        for group in range(group_count):
            for item in range(per_group):
                source_id = f"game-{group:03d}"
                records.append(make_record(
                    source_id,
                    [(vector(float(group)), 3), (vector(-1.0), 2)],
                    position_id=f"pos-{group:03d}-{item}",
                ))
        return records

    def test_split_is_deterministic_and_grouped_by_source_game(self):
        records = self.make_groups(10, 2)
        train, test = split_records(records, test_fraction=0.2, seed=123)
        train_again, test_again = split_records(
            records, test_fraction=0.2, seed=123,
        )
        self.assertEqual([r["position_id"] for r in train],
                         [r["position_id"] for r in train_again])
        self.assertEqual([r["position_id"] for r in test],
                         [r["position_id"] for r in test_again])
        self.assertEqual(len(test), 4)
        self.assertEqual(len(train), 16)
        self.assertEqual(len({r["source_game_id"] for r in test}), 2)
        self.assertFalse(
            {r["source_game_id"] for r in train}
            & {r["source_game_id"] for r in test}
        )
        all_ids = {r["position_id"] for r in train + test}
        self.assertEqual(all_ids, {r["position_id"] for r in records})
        # Все записи одной исходной партии остаются в одной части.
        by_source = {}
        for record in train + test:
            by_source.setdefault(record["source_game_id"], []).append(record)
        for source_records in by_source.values():
            parts = {
                any(r is train_record for train_record in train)
                for r in source_records
            }
            self.assertEqual(len(parts), 1)

    def test_group_assignment_does_not_depend_on_record_order(self):
        records = self.make_groups(10, 2)
        train_a, test_a = split_records(records, seed=55)
        reversed_records = list(reversed(records))
        train_b, test_b = split_records(reversed_records, seed=55)
        self.assertEqual({r["source_game_id"] for r in train_a},
                         {r["source_game_id"] for r in train_b})
        self.assertEqual({r["source_game_id"] for r in test_a},
                         {r["source_game_id"] for r in test_b})

    def test_split_edge_cases_and_validation(self):
        one = [make_record("g0", [(vector(0.0), 1), (vector(1.0), 0)])]
        train, test = split_records(one, test_fraction=0.2, seed=1)
        self.assertEqual(len(train), 1)
        self.assertEqual(test, [])

        two = [
            make_record("g0", [(vector(0.0), 1), (vector(1.0), 0)]),
            make_record("g1", [(vector(0.0), 1), (vector(1.0), 0)]),
        ]
        train, test = split_records(two, test_fraction=0.2, seed=1)
        self.assertEqual((len(train), len(test)), (1, 1))

        without_source = make_record(
            None, [(vector(0.0), 1), (vector(1.0), 0)],
        )
        without_source.pop("source_game_id")
        train, test = split_records([without_source], seed=1)
        self.assertEqual(len(train), 1)

        missing_group = make_record("g0", [(vector(0.0), 1), (vector(1.0), 0)])
        missing_group.pop("source_game_id")
        missing_group.pop("position_id")
        with self.assertRaises(ValueError):
            split_records([missing_group], seed=1)
        for fraction in (0.0, 1.0, -0.1, 1.1, math.nan, True, "0.2"):
            with self.subTest(fraction=fraction):
                with self.assertRaises(ValueError):
                    split_records(two, test_fraction=fraction)
        with self.assertRaises(ValueError):
            split_records(two, seed=1.5)


class TrainingTests(unittest.TestCase):
    def test_normalization_uses_only_active_training_rows(self):
        record = make_record(
            "g", [
                (vector(2.0, mortgage_reserve=4.0), 1),
                (vector(6.0, mortgage_reserve=8.0), 0),
            ],
            inactive=(0,),
        )
        mean, std = compute_normalization([record])
        self.assertEqual(len(mean), FEATURE_COUNT)
        self.assertEqual(mean[0], 4.0)
        self.assertEqual(mean[1], 6.0)
        self.assertEqual(std[0], 2.0)
        self.assertEqual(std[1], 2.0)
        # Признаки выбывшего игрока (нули) не входят в статистику.
        self.assertEqual(mean[2], 0.0)
        self.assertEqual(std[2], 1.0)

    def test_separable_training_reaches_low_loss_and_generalizes(self):
        records = []
        for index in range(40):
            a = float(index - 20)
            b = float((index * 7) % 13 - 6)
            if a == b:
                b += 1.0
            if a > b:
                players = [(vector(a), 10), (vector(b), 0)]
            else:
                players = [(vector(a), 0), (vector(b), 10)]
            records.append(make_record(
                f"game-{index:03d}", players,
                position_id=f"pos-{index:03d}",
            ))
        train, test = split_records(records, test_fraction=0.2, seed=77)
        model = fit_softmax(train, max_iter=300)
        self.assertEqual(len(model.weights), FEATURE_COUNT)
        self.assertEqual(model.metadata["fit"]["regularization_l2"], 0.0)
        self.assertTrue(model.metadata["fit"]["converged"])
        self.assertLess(model.metadata["fit"]["final_loss"], 0.05)
        train_metrics = evaluate_records(model, train)
        test_metrics = evaluate_records(model, test)
        self.assertLess(train_metrics["cross_entropy"], 0.1)
        self.assertLess(test_metrics["cross_entropy"], 0.2)
        self.assertGreater(model.weights[0], 0.0)

    def test_training_is_deterministic(self):
        records = []
        for index in range(12):
            records.append(make_record(
                f"game-{index:03d}",
                [(vector(float(index)), 4), (vector(float(-index)), 1)],
            ))
        first = fit_softmax(records, max_iter=100)
        second = fit_softmax(records, max_iter=100)
        self.assertEqual(first.weights, second.weights)
        self.assertEqual(first.mean, second.mean)
        self.assertEqual(first.std, second.std)

    def test_train_model_split_metrics_and_mixed_player_counts(self):
        records = []
        for index in range(25):
            active = 2 + index % 3
            players = []
            for player in range(active):
                players.append((vector((index + player) / 10.0), 0))
            wins = [0] * active
            for continuation in range(10):
                winner = (index + continuation) % active
                wins[winner] += 1
            players = [
                (features, wins[player])
                for player, (features, _) in enumerate(players)
            ]
            records.append(make_record(
                f"game-{index:03d}", players,
                inactive=(0, 0) if active == 2 else (),
            ))
        model, summary = train_model(
            records, test_fraction=0.2, split_seed=99, max_iter=300,
            model_version="v-test",
        )
        self.assertEqual(summary["split"]["train_positions"], 20)
        self.assertEqual(summary["split"]["test_positions"], 5)
        self.assertEqual(summary["split"]["train_source_games"], 20)
        self.assertEqual(summary["split"]["test_source_games"], 5)
        self.assertEqual(model.metadata["model_version"], "v-test")
        self.assertEqual(model.metadata["metrics"]["train"]["positions"], 20)
        self.assertEqual(model.metadata["metrics"]["test"]["positions"], 5)
        self.assertEqual(
            summary["metrics"]["train"]["cross_entropy"],
            model.metadata["metrics"]["train"]["cross_entropy"],
        )
        self.assertTrue(math.isfinite(
            summary["metrics"]["test"]["cross_entropy"]))
        for metrics in (summary["metrics"]["train"],
                        summary["metrics"]["test"]):
            self.assertEqual(metrics["continuations"], metrics["positions"] * 10)

    def test_evaluate_records_matches_manual_cross_entropy(self):
        model = sample_model()
        records = [
            make_record("g0", [(vector(1.0), 3), (vector(-1.0), 2)]),
            make_record("g1", [(vector(2.0), 1), (vector(0.0), 4)]),
        ]
        metrics = evaluate_records(model, records)
        expected_loss = 0.0
        total = 0
        for record in records:
            features = [p["features"] for p in record["players"]]
            wins = [p["wins"] for p in record["players"]]
            log_probabilities = model.log_probabilities(features)
            for win, log_probability in zip(wins, log_probabilities):
                expected_loss -= win * log_probability
            total += record["total_continuations"]
        self.assertEqual(metrics["positions"], 2)
        self.assertEqual(metrics["active_players"], 4)
        self.assertEqual(metrics["continuations"], 10)
        self.assertAlmostEqual(metrics["cross_entropy"], expected_loss / total,
                               places=15)
        self.assertEqual(evaluate_records(model, [])["cross_entropy"], None)

    def test_training_validates_records_and_arguments(self):
        good = make_record("g0", [(vector(1.0), 2), (vector(0.0), 1)])
        with self.assertRaises(ValueError):
            fit_softmax([])
        with self.assertRaises(ValueError):
            fit_softmax([good], max_iter=0)
        with self.assertRaises(ValueError):
            fit_softmax([good], gtol=0.0)
        with self.assertRaises(ValueError):
            fit_softmax([good], ftol=math.nan)
        with self.assertRaises(ValueError):
            train_model([])

        bad_schema = json.loads(json.dumps(good))
        bad_schema["feature_schema_version"] = 999
        with self.assertRaises(ValueError):
            fit_softmax([bad_schema])

        missing_features = json.loads(json.dumps(good))
        missing_features["players"][0]["features"] = None
        with self.assertRaises(ValueError):
            fit_softmax([missing_features])

        wrong_length = json.loads(json.dumps(good))
        wrong_length["players"][0]["features"].pop()
        with self.assertRaises(ValueError):
            fit_softmax([wrong_length])

        non_finite = json.loads(json.dumps(good))
        non_finite["players"][0]["features"][0] = math.inf
        with self.assertRaises(ValueError):
            fit_softmax([non_finite])

        wrong_total = json.loads(json.dumps(good))
        wrong_total["total_continuations"] = 9
        with self.assertRaises(ValueError):
            fit_softmax([wrong_total])

        inactive_win = json.loads(json.dumps(good))
        inactive_win["players"].append({
            "id": 2, "active": False, "features": None, "wins": 1,
        })
        with self.assertRaises(ValueError):
            fit_softmax([inactive_win])

        negative_win = json.loads(json.dumps(good))
        negative_win["players"][0]["wins"] = -1
        negative_win["total_continuations"] = 0
        with self.assertRaises(ValueError):
            fit_softmax([negative_win])

        bad_active_count = json.loads(json.dumps(good))
        bad_active_count["active_player_count"] = 3
        with self.assertRaises(ValueError):
            fit_softmax([bad_active_count])

    def test_cli_writes_model_and_prints_summary(self):
        records = []
        for index in range(10):
            records.append(make_record(
                f"game-{index:03d}",
                [(vector(float(index)), 5), (vector(-float(index)), 5)],
            ))
        with tempfile.TemporaryDirectory() as tmp:
            dataset = Path(tmp) / "dataset.jsonl"
            output = Path(tmp) / "nested" / "model.json"
            with dataset.open("w", encoding="utf-8") as file:
                for record in records:
                    file.write(json.dumps(record, ensure_ascii=False) + "\n")
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = main([
                    "--dataset", str(dataset),
                    "--output", str(output),
                    "--max-iter", "150",
                    "--model-version", "cli-v1",
                ])
            self.assertEqual(code, 0)
            summary = json.loads(stdout.getvalue())
            self.assertEqual(summary["model_version"], "cli-v1")
            self.assertEqual(summary["split"]["train_positions"], 8)
            self.assertEqual(summary["split"]["test_positions"], 2)
            self.assertEqual(len(summary["weights"]), FEATURE_COUNT)
            self.assertTrue(output.exists())
            loaded = SoftmaxModel.load(output)
            self.assertEqual(loaded.weights, tuple(summary["weights"]))
            self.assertEqual(loaded.metadata["model_version"], "cli-v1")
            self.assertEqual(
                loaded.metadata["metrics"]["test"]["positions"], 2,
            )


if __name__ == "__main__":
    unittest.main()
