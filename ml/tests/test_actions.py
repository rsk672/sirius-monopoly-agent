import unittest
from unittest.mock import patch

from engine import BOARD, Game, Player
from ml.actions import (
    ActionScore,
    CannotRaiseFundsError,
    available_actions,
    choose_best_action,
    choose_funding_action,
    evaluate_action,
    evaluate_actions,
    money_raising_actions,
    negative_balance_limit,
    plan_funding,
    required_cash,
    simulate_action,
    win_probability,
)
from ml.features import FEATURE_COUNT
from ml.model import SoftmaxModel
from ml.snapshot import copy_game, state_fingerprint


class RecordingModel:
    """Модель для проверки пересчёта признаков и порядка игроков.

    Использует Softmax по выбранному признаку и записывает все векторы,
    переданные в ``probabilities``.
    """

    def __init__(self, feature_index=0, scale=1.0):
        self.feature_index = feature_index
        self.scale = scale
        self.calls = []
        self.last_probabilities = None

    def probabilities(self, vectors):
        vectors = [tuple(vector) for vector in vectors]
        self.calls.append(vectors)
        scores = [self.scale * vector[self.feature_index] for vector in vectors]
        peak = max(scores)
        weights = [pow(2.718281828459045, score - peak) for score in scores]
        total = sum(weights)
        result = tuple(weight / total for weight in weights)
        self.last_probabilities = result
        return result


def make_game(n=2, active=0, seed=7):
    return Game([Player(i, chr(65 + i)) for i in range(n)], seed=seed,
                record=False)


def fake_feature(game, player):
    """Быстрая подмена 23 признаков для проверки усреднения исходов."""
    values = [0.0] * FEATURE_COUNT
    values[0] = float(player.cash)
    values[1] = float(player.pos)
    values[2] = float(player.jail)
    values[3] = float(player.out)
    return tuple(values)


def softmax_cash_model(cash_weight=0.01, pos_weight=0.0):
    weights = [0.0] * FEATURE_COUNT
    weights[0] = cash_weight
    weights[1] = pos_weight
    return SoftmaxModel(
        weights=tuple(weights),
        mean=(0.0,) * FEATURE_COUNT,
        std=(1.0,) * FEATURE_COUNT,
    )


class ActionExpansionTests(unittest.TestCase):
    def test_available_actions_expands_bank_build_and_skips_forbidden(self):
        game = make_game(n=3)
        player = game.players[0]
        player.cash = 500
        game.owners[1] = game.owners[3] = 0
        game.levels[1], game.levels[3] = 1, 0
        game.owners[5] = 0
        game.owners[12] = 0
        game.mortgaged[12] = True

        actions = available_actions(game)
        self.assertIn({"type": "roll"}, actions)
        self.assertIn({"type": "build", "lot": 3}, actions)
        self.assertNotIn({"type": "build", "lot": 1}, actions)
        self.assertIn({"type": "sell_building", "lot": 1}, actions)
        self.assertIn({"type": "mortgage", "lot": 5}, actions)
        self.assertNotIn({"type": "mortgage", "lot": 1}, actions)
        self.assertIn({"type": "redeem", "lot": 12}, actions)
        forbidden = {"offer", "sell", "release", "counter"}
        self.assertFalse(any(action["type"] in forbidden for action in actions))

    def test_available_actions_in_buy_debt_and_reply_phases(self):
        game = make_game(n=2)
        player = game.players[0]
        player.cash = 100
        player.pos = 1  # свободная Житная улица, цена 60
        game.phase = "buy"
        buy_actions = available_actions(game)
        self.assertIn({"type": "buy"}, buy_actions)
        self.assertIn({"type": "auction"}, buy_actions)

        player.cash = 10
        self.assertNotIn({"type": "buy"}, available_actions(game))
        self.assertIn({"type": "auction"}, available_actions(game))

        # Залог станции делает покупку доступной после получения денег, но
        # в текущем состоянии движок её пока не предлагает.
        game.owners[5] = 0

        game.phase = "debt"
        game.debts = [{"payer": 0, "amount": 100, "reason": "долг",
                       "recipient": None, "move_after": False}]
        debt_actions = available_actions(game)
        self.assertTrue(debt_actions)
        self.assertTrue(all(action["type"] in
                            {"mortgage", "sell_building", "sell_group"}
                            for action in debt_actions))

        game.phase = "reply"
        game.trade = {"from": 1, "to": 0, "lot": 1, "price": 70}
        reply_actions = available_actions(game)
        self.assertIn({"type": "accept"}, reply_actions)
        self.assertIn({"type": "reject"}, reply_actions)
        self.assertNotIn({"type": "counter"}, reply_actions)


class DeterministicActionTests(unittest.TestCase):
    def test_evaluate_action_recomputes_all_features_for_active_players(self):
        game = make_game(n=3)
        game.players[2].out = True
        game.players[0].cash = 200
        game.players[0].pos = 1
        game.owners[1] = 0
        before = state_fingerprint(game, include_rng=True)
        model = RecordingModel()

        probability = evaluate_action(
            model, game, {"type": "mortgage", "lot": 1},
        )

        self.assertEqual(len(model.calls), 1)
        vectors = model.calls[0]
        self.assertEqual(len(vectors), 2)  # выбывший игрок не участвует
        self.assertTrue(all(len(vector) == FEATURE_COUNT for vector in vectors))
        self.assertEqual(vectors[0][0], 230.0)  # +30 залога за Житную
        self.assertEqual(vectors[1][0], game.players[1].cash)
        self.assertAlmostEqual(probability, model.last_probabilities[0])
        self.assertEqual(state_fingerprint(game, include_rng=True), before)

    def test_evaluate_action_can_target_any_active_player(self):
        game = make_game(n=2)
        game.players[0].cash = 500
        game.players[1].cash = 100
        game.owners[5] = 0
        model = RecordingModel()
        probability = evaluate_action(
            model, game, {"type": "mortgage", "lot": 5}, player_id=1,
        )
        self.assertAlmostEqual(probability, model.last_probabilities[1])

    def test_build_adds_one_house_and_hotel_upgrade_is_legal(self):
        game = make_game(n=2)
        player = game.players[0]
        player.cash = 500
        game.owners[1] = game.owners[3] = 0
        game.levels[1] = game.levels[3] = 4
        model = RecordingModel()

        evaluate_action(model, game, {"type": "build", "lot": 1})
        state = simulate_action(game, {"type": "build", "lot": 1})
        self.assertEqual(state.levels[1], 5)
        self.assertEqual(state.levels[3], 4)
        self.assertEqual(state.players[0].cash, 500 - BOARD[1].build)
        # Оригинальная партия не изменена.
        self.assertEqual(game.levels[1], 4)
        self.assertEqual(player.cash, 500)

    def test_sell_building_and_sell_group_follow_engine_rules(self):
        game = make_game(n=2)
        player = game.players[0]
        player.cash = 10
        game.owners[1] = game.owners[3] = 0
        game.levels[1] = 1
        game.levels[3] = 0
        model = RecordingModel()

        evaluate_action(model, game, {"type": "sell_building", "lot": 1})
        self.assertEqual(model.calls[0][0][0], 10 + BOARD[1].build // 2)

        state = simulate_action(game, {"type": "sell_building", "lot": 1})
        self.assertEqual(state.levels[1], 0)
        self.assertEqual(state.players[0].cash,
                         10 + BOARD[1].build // 2)

        # Отель и невозможность разменять его на дома дают sell_group.
        hotel_game = make_game(n=2)
        hotel_game.players[0].cash = 10
        hotel_game.owners[1] = hotel_game.owners[3] = 0
        hotel_game.levels[1] = hotel_game.levels[3] = 5
        # Правило движка: sell_group доступен, когда в банке мало домов.
        with patch.object(Game, "stock",
                          return_value={"houses": 0, "hotels": 12}):
            self.assertIn(
                {"type": "sell_group", "lot": 1},
                available_actions(hotel_game),
            )
            sold = simulate_action(
                hotel_game, {"type": "sell_group", "lot": 1},
            )
        self.assertEqual(sold.levels[1], 0)
        self.assertEqual(sold.levels[3], 0)
        expected_gain = sum(
            hotel_game.levels[i] * (BOARD[i].build // 2)
            for i in (1, 3)
        )
        self.assertEqual(sold.players[0].cash, 10 + expected_gain)

    def test_redeem_pays_mortgage_with_interest(self):
        game = make_game(n=2)
        player = game.players[0]
        player.cash = 100
        game.owners[1] = 0
        game.mortgaged[1] = True
        cost = BOARD[1].mortgage + BOARD[1].interest
        self.assertEqual(required_cash(game, {"type": "redeem", "lot": 1}),
                         cost)
        state = simulate_action(game, {"type": "redeem", "lot": 1})
        self.assertFalse(state.mortgaged[1])
        self.assertEqual(state.players[0].cash, 100 - cost)

    def test_negative_balance_is_allowed_only_up_to_first_three_features(self):
        game = make_game(n=2)
        player = game.players[0]
        player.pos = 1  # Житная, цена 60
        player.cash = 20
        game.phase = "buy"
        # Есть незаложенная станция: залог 100 доступен.
        game.owners[5] = 0
        self.assertEqual(negative_balance_limit(game, player), 20 + 100)
        state = simulate_action(game, {"type": "buy"})
        self.assertEqual(state.players[0].cash, -40)
        self.assertEqual(state.owners[1], 0)
        self.assertEqual(game.players[0].cash, 20)
        self.assertEqual(game.owners[1], -1)

        poor = make_game(n=2)
        poor.players[0].pos = 1
        poor.players[0].cash = 0
        poor.phase = "buy"
        self.assertEqual(negative_balance_limit(poor, poor.players[0]), 0)
        with self.assertRaises(ValueError):
            simulate_action(poor, {"type": "buy"})
        with self.assertRaises(ValueError):
            simulate_action(poor, {"type": "buy"},
                            allow_negative_balance=False)


class StochasticActionTests(unittest.TestCase):
    def test_jail_roll_averages_36_dice_outcomes_not_features(self):
        game = make_game(n=2)
        game.players[0].pos = 10
        game.players[0].jail = 3
        game.players[0].cash = 300
        game.players[1].cash = 300
        model = SoftmaxModel(
            weights=tuple(
                0.002 if i == 0 else (0.3 if i == 1 else 0.0)
                for i in range(FEATURE_COUNT)
            ),
            mean=(0.0,) * FEATURE_COUNT,
            std=(1.0,) * FEATURE_COUNT,
        )

        calls = []

        def fake_draw(self, player, deck, kind):
            return self._advance()

        with patch("ml.actions.feature_vector", fake_feature), \
                patch.object(Game, "_draw_card", fake_draw):
            result = evaluate_action(model, game, {"type": "roll"})

            expected = 0.0
            for first in range(1, 7):
                for second in range(1, 7):
                    clone = copy_game(game)
                    values = iter([(first - 0.5) / 6, (second - 0.5) / 6])

                    def fixed_dice(stream):
                        if stream != "dice":
                            raise AssertionError(stream)
                        return next(values)

                    clone.random = fixed_dice
                    self.assertTrue(clone.apply({"type": "roll"}))
                    vectors = [fake_feature(clone, p)
                               for p in clone.players if not p.out]
                    expected += model.probabilities(vectors)[0] / 36.0

            self.assertEqual(len(available_actions(game)), 2)
            self.assertIn({"type": "bail"}, available_actions(game))
            self.assertAlmostEqual(result, expected, places=12)

            # Усреднение признаков дало бы другой результат из-за
            # нелинейности Softmax.
            avg_vectors = []
            for seat in range(2):
                sums = [0.0] * FEATURE_COUNT
                for first in range(1, 7):
                    for second in range(1, 7):
                        clone = copy_game(game)
                        values = iter([(first - 0.5) / 6,
                                       (second - 0.5) / 6])
                        clone.random = lambda stream, it=values: next(it)
                        clone.apply({"type": "roll"})
                        vector = fake_feature(clone, clone.players[seat])
                        for i, value in enumerate(vector):
                            sums[i] += value / 36.0
                avg_vectors.append(tuple(sums))
            # Выбывших нет; порядок активных совпадает с местами.
            self.assertNotAlmostEqual(
                model.probabilities(avg_vectors)[0], result, places=4,
            )
            self.assertTrue(calls == [])

    def test_jail_card_release_is_compared_with_roll_only_in_jail(self):
        game = make_game(n=2)
        player = game.players[0]
        player.pos = 10
        player.jail = 3
        player.tokens = ["Шанс"]
        player.cash = 200
        game.players[1].cash = 200

        actions = available_actions(game)
        self.assertIn({"type": "release"}, actions)
        self.assertIn({"type": "roll"}, actions)
        self.assertIn({"type": "bail"}, actions)

        released = simulate_action(game, {"type": "release"})
        self.assertEqual(released.players[0].tokens, [])
        self.assertEqual(released.players[0].jail, 0)
        self.assertEqual(player.tokens, ["Шанс"])
        self.assertEqual(player.jail, 3)

        model = softmax_cash_model()
        with patch("ml.actions.feature_vector", fake_feature), \
                patch.object(Game, "_draw_card",
                             lambda self, p, deck, kind: self._advance()):
            release_score = evaluate_action(
                model, game, {"type": "release"},
            )
            roll_score = evaluate_action(model, game, {"type": "roll"})
            self.assertTrue(0.0 <= release_score <= 1.0)
            self.assertTrue(0.0 <= roll_score <= 1.0)

        # Вне тюрьмы карта не является доступным действием.
        player.jail = 0
        self.assertNotIn({"type": "release"}, available_actions(game))

    def test_roll_with_chance_cards_enumerates_weighted_outcomes(self):
        game = make_game(n=2)
        game.players[0].pos = 5  # из 5 можно попасть на Шанс и Казну
        game.players[0].cash = 400
        game.players[1].cash = 400
        model = softmax_cash_model()
        before = state_fingerprint(game, include_rng=True)
        with patch("ml.actions.feature_vector", fake_feature):
            probability = evaluate_action(model, game, {"type": "roll"})
        self.assertTrue(0.0 <= probability <= 1.0)
        self.assertEqual(state_fingerprint(game, include_rng=True), before)

    def test_choose_best_action_uses_max_and_first_on_tie(self):
        game = make_game(n=2)
        game.players[0].cash = 100
        game.players[0].pos = 1
        game.phase = "buy"
        constant = SoftmaxModel(
            weights=(0.0,) * FEATURE_COUNT,
            mean=(0.0,) * FEATURE_COUNT,
            std=(1.0,) * FEATURE_COUNT,
        )
        with patch("ml.actions.feature_vector", fake_feature):
            scored = evaluate_actions(model=constant, game=game)
            self.assertTrue(all(isinstance(item, ActionScore)
                                for item in scored))
            best = choose_best_action(constant, game)
            self.assertEqual(best, {"type": "buy"})
            self.assertEqual(best, max(
                scored, key=lambda item: item.probability,
            ).action)

            # Положительный вес кэша выбирает отказ от покупки.
            self.assertEqual(
                choose_best_action(softmax_cash_model(), game),
                {"type": "auction"},
            )
            # Отрицательный вес выбирает покупку: она уменьшает кэш.
            negative = SoftmaxModel(
                weights=tuple(
                    -0.01 if i == 0 else 0.0
                    for i in range(FEATURE_COUNT)
                ),
                mean=(0.0,) * FEATURE_COUNT,
                std=(1.0,) * FEATURE_COUNT,
            )
            self.assertEqual(
                choose_best_action(negative, game),
                {"type": "buy"},
            )


class FundingTests(unittest.TestCase):
    def test_funding_only_when_needed_and_greedy_by_probability(self):
        game = make_game(n=2)
        player = game.players[0]
        player.cash = 0
        game.owners[1] = 0  # залог 30
        game.owners[5] = 0  # залог 100
        model = softmax_cash_model()

        with patch("ml.actions.feature_vector", fake_feature):
            self.assertIsNone(
                choose_funding_action(model, game, needed_cash=0)
            )
            action = choose_funding_action(model, game, needed_cash=80)
            self.assertEqual(action, {"type": "mortgage", "lot": 5})
            # При уже достаточных деньгах залог не предлагается.
            player.cash = 100
            self.assertIsNone(
                choose_funding_action(model, game, needed_cash=80)
            )

    def test_plan_funding_is_sequential_legal_and_does_not_mutate_game(self):
        game = make_game(n=2)
        player = game.players[0]
        player.cash = 10
        game.owners[1] = 0  # 30
        game.owners[5] = 0  # 100
        model = softmax_cash_model()
        before = state_fingerprint(game, include_rng=True)

        with patch("ml.actions.feature_vector", fake_feature):
            plan = plan_funding(model, game, needed_cash=130)

        self.assertEqual(len(plan), 2)
        self.assertTrue(all(action["type"] == "mortgage" for action in plan))
        self.assertEqual(state_fingerprint(game, include_rng=True), before)

        clone = copy_game(game)
        for action in plan:
            self.assertIn(action, money_raising_actions(clone))
            self.assertTrue(clone.apply(action))
        self.assertGreaterEqual(clone.players[0].cash, 130)

    def test_buildings_are_sold_before_mortgaging_their_group(self):
        game = make_game(n=2)
        player = game.players[0]
        player.cash = 0
        game.owners[1] = game.owners[3] = 0
        game.levels[1] = 1

        actions = money_raising_actions(game)
        self.assertEqual(actions, [{"type": "sell_building", "lot": 1}])

        state = simulate_action(game, {"type": "sell_building", "lot": 1})
        after = money_raising_actions(state)
        self.assertIn({"type": "mortgage", "lot": 1}, after)
        self.assertIn({"type": "mortgage", "lot": 3}, after)

    def test_plan_funding_can_exclude_lots_needed_for_target_action(self):
        game = make_game(n=2)
        player = game.players[0]
        player.cash = 0
        game.owners[1] = 0  # 30, нельзя трогать группу под застройку
        game.owners[5] = 0  # 100
        model = softmax_cash_model()
        before = state_fingerprint(game, include_rng=True)

        with patch("ml.actions.feature_vector", fake_feature):
            plan = plan_funding(model, game, 50, excluded_lots={1})
        self.assertEqual(plan, [{"type": "mortgage", "lot": 5}])
        self.assertEqual(state_fingerprint(game, include_rng=True), before)

        with patch("ml.actions.feature_vector", fake_feature):
            with self.assertRaises(ValueError):
                plan_funding(model, game, 50, excluded_lots={999})
            with self.assertRaises(ValueError):
                plan_funding(model, game, 50, excluded_lots={-1})
            with self.assertRaises(CannotRaiseFundsError):
                plan_funding(model, game, 50, excluded_lots={5})

    def test_cannot_raise_funds_raises(self):
        game = make_game(n=2)
        game.players[0].cash = 10
        with patch("ml.actions.feature_vector", fake_feature):
            with self.assertRaises(CannotRaiseFundsError):
                choose_funding_action(softmax_cash_model(), game, 50)
            with self.assertRaises(CannotRaiseFundsError):
                plan_funding(softmax_cash_model(), game, 50)

    def test_jail_funding_for_bail_and_comparison_candidate(self):
        game = make_game(n=2)
        player = game.players[0]
        player.pos = 10
        player.jail = 3
        player.cash = 10
        game.owners[5] = 0
        # Денег на немедленный штраф пока нет, поэтому движок не даёт bail.
        self.assertNotIn({"type": "bail"}, available_actions(game))
        with patch("ml.actions.feature_vector", fake_feature):
            plan = plan_funding(softmax_cash_model(), game, needed_cash=50)
        self.assertEqual(plan, [{"type": "mortgage", "lot": 5}])

        # После получения денег становятся доступны оба варианта.
        funded = simulate_action(game, plan[0])
        self.assertIn({"type": "bail"}, available_actions(funded))
        self.assertIn({"type": "roll"}, available_actions(funded))


class DebtPhaseTests(unittest.TestCase):
    def test_debt_phase_funding_stops_when_debt_is_paid(self):
        game = make_game(n=2)
        player = game.players[0]
        player.cash = 10
        game.owners[5] = 0
        game.phase = "debt"
        game.debts = [{"payer": 0, "amount": 60, "reason": "аренда",
                       "recipient": 1, "move_after": False}]
        with patch("ml.actions.feature_vector", fake_feature):
            plan = plan_funding(softmax_cash_model(), game, needed_cash=60)
        self.assertEqual(plan, [{"type": "mortgage", "lot": 5}])
        clone = copy_game(game)
        self.assertTrue(clone.apply(plan[0]))
        # Долг оплачен, ход перешёл следующему игроку.
        self.assertEqual(clone.phase, "roll")
        self.assertEqual(clone.active, 1)
        self.assertEqual(clone.players[1].cash, game.players[1].cash + 60)

    def test_finished_game_uses_result_even_with_several_survivors(self):
        game = make_game(n=3)
        game.players[0].cash += 10
        game.players[1].cash += 10
        game._finish("capital")
        model = RecordingModel()
        self.assertEqual([win_probability(model, game, i) for i in range(3)],
                         [0.5, 0.5, 0.0])
        self.assertEqual(model.calls, [])

    def test_win_probability_of_inactive_player_is_zero(self):
        game = make_game(n=2)
        game.players[1].out = True
        model = RecordingModel()
        self.assertEqual(win_probability(model, game, 1), 0.0)
        self.assertEqual(model.calls, [])
        self.assertEqual(win_probability(model, game, 0), 1.0)


if __name__ == "__main__":
    unittest.main()
