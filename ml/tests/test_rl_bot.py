import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bots.bots import BOTS, BotConfig
from bots.rl_bot_1 import RLBot1
from engine import BOARD, GROUPS, Game, Player
from ml.actions import available_actions
from ml.auction import AuctionBidRounds
from ml.features import FEATURE_COUNT
from ml.model import SoftmaxModel
from ml.snapshot import copy_game, state_fingerprint


def make_game(n=2, cash=1000, seed=7):
    return Game(
        [Player(i, chr(65 + i), cash=cash) for i in range(n)],
        seed=seed,
        record=False,
    )


def fake_features(game, player):
    """Быстрые признаки для проверки решений бота.

    Используются специальные позиции вектора, чтобы модельные веса в тестах
    задавали нужное предпочтение без расчёта полного прогноза.
    """
    values = [0.0] * FEATURE_COUNT
    owned = [i for i, owner in enumerate(game.owners) if owner == player.id]
    values[0] = float(player.cash)
    values[3] = float(sum(not game.mortgaged[i] for i in owned))
    complete = 0
    for indices in GROUPS.values():
        if all(game.owners[i] == player.id for i in indices):
            complete += 1
    values[5] = float(complete)
    values[15] = float(sum(game.levels[i] for i in owned))
    values[16] = 1.0 if player.jail == 0 else 0.0
    values[17] = (1.0 if game.owners[5] == player.id
                  and not game.mortgaged[5] else 0.0)
    values[18] = 1.0 if game.owners[5] == player.id else 0.0
    return tuple(values)


def make_model(weights):
    vector = [0.0] * FEATURE_COUNT
    for index, value in weights.items():
        vector[index] = float(value)
    return SoftmaxModel(
        weights=tuple(vector),
        mean=(0.0,) * FEATURE_COUNT,
        std=(1.0,) * FEATURE_COUNT,
    )


class RollHorizonRegressionTests(unittest.TestCase):
    def test_seed_91002_round_20(self):
        # Сохранённая позиция перед решением RL. До исправления бот
        # закладывал 21 ради выкупа 14 и тут же выкупал 21 с процентами.
        game = make_game(n=4, seed=91002)
        game.round, game.active = 20, 3
        for p, cash, pos in zip(game.players, (1559, 291, 1045, 27), (24, 31, 18, 38)):
            p.cash, p.pos = cash, pos
        holdings = (
            (12,), (1, 9, 13, 19, 24, 26, 34, 39),
            (3, 5, 6, 8, 15, 16, 18, 27, 29), (14, 21, 23, 25, 31, 32, 37),
        )
        for owner, lots in enumerate(holdings):
            for lot in lots:
                game.owners[lot] = owner
        game.mortgaged[14] = True
        before = state_fingerprint(game, include_rng=True)
        self.assertEqual(RLBot1().choose_action(game), {"type": "roll"})
        self.assertEqual(state_fingerprint(game, include_rng=True), before)


class RLBotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.counter = 0
        self.feature_patch = patch(
            "ml.actions.feature_vector", fake_features,
        )
        self.feature_patch.start()
        self.addCleanup(self.feature_patch.stop)

    def make_bot(self, weights=None, **kwargs):
        self.counter += 1
        path = Path(self.temp.name) / f"model_{self.counter}.json"
        make_model(weights or {}).save(path)
        if kwargs:
            return RLBot1(model_path=path, **kwargs)
        return RLBot1(model_path=path)

    def assert_legal(self, game, action):
        clone = copy_game(game)
        self.assertTrue(clone.apply(action),
                        f"Действие недопустимо движком: {action!r}")

    # ------------------------------------------------------------------
    # Регистрация и загрузка модели
    # ------------------------------------------------------------------

    def test_registered_and_bot_config_creates_strategy(self):
        self.assertIn("rl", BOTS)
        self.assertIs(BOTS["rl"]["bot_class"], RLBot1)
        self.assertEqual(BOTS["rl"]["name"], "RL-бот")
        path = Path(self.temp.name) / "registered.json"
        make_model({0: 0.01}).save(path)
        bot = BotConfig("RL", "rl", {"model_path": str(path)}).create(1, 42)
        self.assertIsInstance(bot.strategy, RLBot1)
        self.assertEqual(bot.strategy.model_path, path)
        # GUI передаёт reserve всем эвристическим стратегиям; для RL-бота
        # параметр должен приниматься, но не влиять на загрузку модели.
        gui_bot = BotConfig("RL GUI", "rl", {
            "model_path": str(path), "reserve": 200,
        }).create(2, 42)
        self.assertIsInstance(gui_bot.strategy, RLBot1)
        self.assertEqual(gui_bot.strategy.model_path, path)

    def test_missing_and_invalid_model_files_are_rejected(self):
        missing = Path(self.temp.name) / "missing.json"
        with self.assertRaises(FileNotFoundError):
            RLBot1(model_path=missing)
        with self.assertRaises(ValueError):
            RLBot1(model_path=123)
        corrupt = Path(self.temp.name) / "corrupt.json"
        corrupt.write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            RLBot1(model_path=corrupt)

    def test_copy_game_does_not_deepcopy_model_or_cache(self):
        path = Path(self.temp.name) / "copy.json"
        make_model({0: 0.01}).save(path)
        bot = BotConfig("RL", "rl", {"model_path": str(path)}).create(0, 42)
        game = Game([bot, Player(1, "B")], seed=42, record=False)
        game.phase = "auction"
        game.auction = dict(lot=1, bid=153, leader=1, next=0,
                            dropped=[False, False])
        bot.strategy._auction_cache["marker"] = AuctionBidRounds({}, {}, {})
        clone = copy_game(game)
        copied = clone.players[0].strategy
        self.assertIsInstance(copied, RLBot1)
        self.assertIsNot(copied, bot.strategy)
        self.assertIs(copied.model, bot.strategy.model)
        self.assertEqual(copied._auction_cache, {})
        self.assertIn("marker", bot.strategy._auction_cache)

    # ------------------------------------------------------------------
    # Фаза покупки
    # ------------------------------------------------------------------

    def test_buy_phase_chooses_direct_purchase_without_mutation(self):
        game = make_game(2, cash=1000)
        game.phase = "buy"
        game.active = 0
        game.players[0].pos = 1
        bot = self.make_bot()
        before = state_fingerprint(game, include_rng=True)
        with patch("bots.rl_bot_1.forecast_auction") as forecast:
            forecast.return_value.chosen_action = {"type": "buy"}
            forecast.return_value.bank_price = BOARD[1].price
            action = bot.choose_action(game)
        self.assertEqual(action, {"type": "buy"})
        self.assert_legal(game, action)
        self.assertEqual(state_fingerprint(game, include_rng=True), before)

    def test_buy_phase_funds_direct_purchase_when_cash_insufficient(self):
        game = make_game(2, cash=1000)
        game.phase = "buy"
        game.active = 0
        game.players[0].pos = 1  # цена 60
        game.players[0].cash = 10
        game.owners[5] = 0  # станция с залогом 100
        bot = self.make_bot({0: 0.01})
        before = state_fingerprint(game, include_rng=True)
        with patch("bots.rl_bot_1.forecast_auction") as forecast:
            forecast.return_value.chosen_action = {"type": "buy"}
            forecast.return_value.bank_price = BOARD[1].price
            action = bot.choose_action(game)
        self.assertEqual(action, {"type": "mortgage", "lot": 5})
        self.assert_legal(game, action)
        self.assertEqual(state_fingerprint(game, include_rng=True), before)

    def test_buy_phase_selects_auction_and_never_generates_trade(self):
        game = make_game(2, cash=1000)
        game.phase = "buy"
        game.active = 0
        game.players[0].pos = 1
        bot = self.make_bot()
        with patch("bots.rl_bot_1.forecast_auction") as forecast:
            forecast.return_value.chosen_action = {"type": "auction"}
            forecast.return_value.bank_price = BOARD[1].price
            action = bot.choose_action(game)
        self.assertEqual(action, {"type": "auction"})
        self.assertNotIn(action["type"], ("offer", "sell", "counter"))
        self.assert_legal(game, action)

    # ------------------------------------------------------------------
    # Фаза броска: обычные действия, стройка, выкуп, тюрьма
    # ------------------------------------------------------------------

    def test_roll_phase_chooses_legal_build_by_model(self):
        game = make_game(2, cash=1000)
        game.players[0].pos = 0
        game.owners[1] = game.owners[3] = 0
        bot = self.make_bot({15: 1.0})
        before = state_fingerprint(game, include_rng=True)
        action = bot.choose_action(game)
        self.assertEqual(action["type"], "build")
        self.assertIn(action, available_actions(game))
        self.assert_legal(game, action)
        self.assertEqual(state_fingerprint(game, include_rng=True), before)

    def test_direct_and_funded_plans_score_the_same_roll(self):
        # На строительство хватает денег. Для выкупа станции 5 нужна
        # закладка станции 15. Все варианты оцениваются после броска.
        game = make_game(cash=60)
        for lot in (1, 3, 5, 15):
            game.owners[lot] = 0
        game.mortgaged[5] = True
        bot = self.make_bot({0: 0.01})
        before = state_fingerprint(game, include_rng=True)
        seen = []

        def score(model, probe, action):
            self.assertEqual(action, {"type": "roll"})
            self.assertEqual(probe.actor.id, 0)
            seen.append((probe.actor.cash, probe.mortgaged[5], sum(probe.levels)))
            return 0.8 if not probe.mortgaged[5] else 0.2

        with patch("bots.rl_bot_1.evaluate_action", side_effect=score):
            first = bot.choose_action(game)
        self.assertIn((60, True, 0), seen)
        self.assertIn((10, True, 1), seen)
        self.assertIn((50, False, 0), seen)
        self.assertEqual(state_fingerprint(game, include_rng=True), before)
        self.assertEqual(first, {"type": "mortgage", "lot": 15})
        self.assertTrue(game.apply(first))
        # Повторный поиск поменял бы цель. Ожидаем исполнение до броска.
        with patch.object(bot, "_choose_roll", side_effect=AssertionError):
            second = bot.choose_action(game)
            self.assertEqual(second, {"type": "redeem", "lot": 5})
            self.assertTrue(game.apply(second))
            self.assertEqual(bot.choose_action(game), {"type": "roll"})
        self.assertEqual(bot._roll_plan, [])

    def test_changed_position_discards_unfinished_plan(self):
        game = make_game(cash=10)
        game.owners[1] = game.owners[3] = game.owners[5] = 0
        bot = self.make_bot({15: 1.0})
        self.assertTrue(game.apply(bot.choose_action(game)))
        self.assertTrue(game.mortgaged[5])
        # Цель всё ещё доступна, но состояние уже не то, которое оценивали.
        game.players[1].cash += 1
        with patch.object(bot, "_choose_roll", return_value={"type": "roll"}) as choose:
            self.assertEqual(bot.choose_action(game), {"type": "roll"})
            choose.assert_called_once()
        self.assertEqual(bot._roll_plan, [])

    def test_snapshot_keeps_its_own_copy_of_the_plan(self):
        bot = BotConfig("RL", "rl", {}).create(0, 7)
        bot.strategy.model = make_model({15: 1.0})
        game = Game([bot, Player(1, "B")], seed=7, record=False)
        bot.cash = 10
        game.owners[1] = game.owners[3] = game.owners[5] = 0
        self.assertTrue(game.apply(bot.choose_action(game)))
        saved = copy_game(game)
        self.assertEqual(saved.actor.choose_action(saved), {"type": "build", "lot": 1})
        self.assertEqual(len(bot.strategy._roll_plan), 2)
        self.assertEqual(bot.choose_action(game), {"type": "build", "lot": 1})

    def test_roll_phase_build_gets_funding_without_mortgaging_target_group(self):
        game = make_game(2, cash=10)
        game.players[0].pos = 0
        game.owners[1] = game.owners[3] = game.owners[5] = 0
        self.assertNotIn({"type": "build", "lot": 1},
                         available_actions(game))
        bot = self.make_bot({15: 1.0})
        action = bot.choose_action(game)
        # Закладка станции не блокирует строительство в группе 0.
        self.assertEqual(action, {"type": "mortgage", "lot": 5})
        self.assert_legal(game, action)

        funded = copy_game(game)
        self.assertTrue(funded.apply(action))
        self.assertEqual(funded.players[0].cash, 110)
        second = bot.choose_action(funded)
        self.assertEqual(second, {"type": "build", "lot": 1})
        self.assert_legal(funded, second)

    def test_roll_phase_redeem_gets_funding_and_finishes_with_redeem(self):
        game = make_game(2, cash=0)
        game.players[0].pos = 0
        game.owners[1] = game.owners[3] = game.owners[6] = 0
        game.owners[5] = 0
        game.mortgaged[5] = True
        cost = BOARD[5].mortgage + BOARD[5].interest
        self.assertEqual(cost, 110)
        bot = self.make_bot({17: 3.0})
        current = copy_game(game)
        actions = []
        for _ in range(10):
            before = state_fingerprint(current, include_rng=True)
            action = bot.choose_action(current)
            self.assertEqual(state_fingerprint(current, include_rng=True),
                             before)
            self.assert_legal(current, action)
            actions.append(action)
            self.assertTrue(current.apply(action))
            if action.get("type") == "redeem":
                break
        self.assertEqual([a["type"] for a in actions],
                         ["mortgage", "mortgage", "mortgage", "redeem"])
        self.assertFalse(current.mortgaged[5])
        self.assertEqual(current.players[0].cash, 0)

    def test_roll_phase_bail_gets_funding_and_then_pays_fine(self):
        game = make_game(2, cash=10)
        game.players[0].pos = 10
        game.players[0].jail = 3
        game.owners[5] = 0
        bot = self.make_bot({16: 1.0})
        self.assertNotIn({"type": "bail"}, available_actions(game))
        first = bot.choose_action(game)
        self.assertEqual(first, {"type": "mortgage", "lot": 5})
        self.assert_legal(game, first)

        funded = copy_game(game)
        self.assertTrue(funded.apply(first))
        second = bot.choose_action(funded)
        self.assertEqual(second, {"type": "bail"})
        self.assert_legal(funded, second)
        self.assertTrue(funded.apply(second))
        self.assertEqual(funded.players[0].jail, 0)
        self.assertEqual(funded.players[0].cash, 110 - 50)

    def test_roll_phase_release_token_only_compared_in_jail(self):
        game = make_game(2, cash=10)
        game.players[0].pos = 10
        game.players[0].jail = 3
        game.players[0].tokens = ["Шанс"]
        bot = self.make_bot({16: 1.0})
        self.assertIn({"type": "release"}, available_actions(game))
        action = bot.choose_action(game)
        self.assertEqual(action, {"type": "release"})
        self.assert_legal(game, action)
        self.assertEqual(game.players[0].tokens, ["Шанс"])
        self.assertEqual(game.players[0].jail, 3)

    def test_roll_phase_never_voluntarily_sells_building(self):
        game = make_game(2, cash=1000)
        game.players[0].pos = 0
        game.owners[1] = game.owners[3] = 0
        game.levels[1] = 1
        self.assertIn({"type": "sell_building", "lot": 1},
                      available_actions(game))
        bot = self.make_bot({15: -1.0})
        # Эта модель раньше предпочитала продать единственный дом. Без
        # непосредственной нехватки денег продажа теперь не перебирается.
        action = bot.choose_action(game)
        self.assertEqual(action, {"type": "roll"})
        self.assert_legal(game, action)

    def test_roll_phase_sells_building_only_when_funding_is_needed(self):
        game = make_game(2, cash=0)
        game.players[0].pos = 0
        game.owners[1] = game.owners[3] = 0
        for lot in (26, 27, 29):
            game.owners[lot] = 0
        game.levels[26] = 1
        bot = self.make_bot({0: 0.01, 15: 1.0})
        self.assertNotIn({"type": "build", "lot": 1},
                         available_actions(game))
        action = bot.choose_action(game)
        self.assertEqual(action, {"type": "sell_building", "lot": 26})
        self.assert_legal(game, action)

        funded = copy_game(game)
        self.assertTrue(funded.apply(action))
        self.assertEqual(funded.players[0].cash, BOARD[26].build // 2)
        second = bot.choose_action(funded)
        self.assertEqual(second["type"], "build")
        self.assertIn(second["lot"], (1, 3))
        self.assert_legal(funded, second)

    def test_roll_phase_never_voluntarily_mortgages(self):
        game = make_game(2, cash=100)
        game.players[0].pos = 0
        game.owners[1] = 0
        available = available_actions(game)
        self.assertIn({"type": "roll"}, available)
        self.assertIn({"type": "mortgage", "lot": 1}, available)
        bot = self.make_bot()
        seen = []

        def scoring(model, game_arg, action):
            seen.append(action)
            return 0.99 if action.get("type") == "mortgage" else 0.10

        with patch("bots.rl_bot_1.evaluate_action", side_effect=scoring):
            action = bot.choose_action(game)
        self.assertEqual(action, {"type": "roll"})
        self.assertEqual(seen, [], "Единственное решение не требует оценки модели")

    # ------------------------------------------------------------------
    # Фазы долга, перевода и ответа
    # ------------------------------------------------------------------

    def test_debt_phase_uses_only_legal_money_raising_action(self):
        game = make_game(2, cash=10)
        game.phase = "debt"
        game.owners[5] = 0
        game.debts = [{"payer": 0, "amount": 60, "reason": "аренда",
                       "recipient": 1, "move_after": False}]
        bot = self.make_bot({0: 0.01})
        before = state_fingerprint(game, include_rng=True)
        action = bot.choose_action(game)
        self.assertEqual(action, {"type": "mortgage", "lot": 5})
        self.assertIn(action, available_actions(game))
        self.assert_legal(game, action)
        self.assertEqual(state_fingerprint(game, include_rng=True), before)

    def test_transfer_phase_redeems_when_beneficial_and_keeps_when_poor(self):
        cost = BOARD[5].mortgage + BOARD[5].interest
        game = make_game(2, cash=1000)
        game.phase = "transfer"
        game.owners[5] = 0
        game.mortgaged[5] = True
        game.trade = {"from": 0, "to": 1, "lot": 5, "price": 100,
                      "countered": True}
        game.players[0].cash = cost + 10
        bot = self.make_bot({17: 3.0})
        action = bot.choose_action(game)
        self.assertEqual(action, {"type": "redeem", "lot": 5})
        self.assertIn(action, available_actions(game))
        self.assert_legal(game, action)

        poor = copy_game(game)
        poor.players[0].cash = cost - 1
        self.assertNotIn({"type": "redeem", "lot": 5},
                         available_actions(poor))
        keep = bot.choose_action(poor)
        self.assertEqual(keep, {"type": "keep_mortgage"})
        self.assert_legal(poor, keep)

    def test_reply_phase_compares_only_accept_and_reject(self):
        game = make_game(2, cash=1000)
        game.phase = "reply"
        game.owners[5] = 0
        game.trade = {"from": 1, "to": 0, "lot": 5, "price": 50}
        self.assertIn("counter", game.actions())
        bot = self.make_bot({18: 3.0})
        before = state_fingerprint(game, include_rng=True)
        action = bot.choose_action(game)
        self.assertIn(action, ({"type": "accept"}, {"type": "reject"}))
        self.assertEqual(action, {"type": "reject"})
        self.assert_legal(game, action)
        self.assertEqual(state_fingerprint(game, include_rng=True), before)

        accept_bot = self.make_bot({18: -3.0})
        accepted = accept_bot.choose_action(game)
        self.assertEqual(accepted, {"type": "accept"})
        self.assert_legal(game, accepted)

    # ------------------------------------------------------------------
    # Аукцион
    # ------------------------------------------------------------------

    def auction_game(self, bid=153, cash=1000):
        game = make_game(2, cash=cash)
        game.phase = "auction"
        game.active = 1
        game.auction = dict(lot=1, bid=bid, leader=1, next=0,
                            dropped=[False, False])
        return game

    def test_auction_bid_is_plus_ten_and_preserves_last_digit(self):
        game = self.auction_game(bid=153)
        bot = self.make_bot()
        rounds = AuctionBidRounds(
            initial={0: 170, 1: 150},
            first_refinement={0: 170, 1: 150},
            second_refinement={0: 170, 1: 150},
        )
        before = state_fingerprint(game, include_rng=True)
        with patch("bots.rl_bot_1.calculate_bid_rounds",
                   return_value=rounds) as calculate:
            action = bot.choose_action(game)
            again = bot.choose_action(game)
        self.assertEqual(action, {"type": "bid", "amount": 163})
        self.assertEqual(again, {"type": "bid", "amount": 163})
        # Повторный вызов в том же аукционе использует кэш ставок.
        self.assertEqual(calculate.call_count, 1)
        self.assert_legal(game, action)
        self.assertEqual(state_fingerprint(game, include_rng=True), before)

    def test_auction_passes_above_limit_or_without_enough_cash(self):
        rounds = AuctionBidRounds(
            initial={0: 160, 1: 150},
            first_refinement={0: 160, 1: 150},
            second_refinement={0: 160, 1: 150},
        )
        game = self.auction_game(bid=153)
        bot = self.make_bot()
        with patch("bots.rl_bot_1.calculate_bid_rounds",
                   return_value=rounds):
            self.assertEqual(bot.choose_action(game), {"type": "pass"})

        high_rounds = AuctionBidRounds(
            initial={0: 170, 1: 150},
            first_refinement={0: 170, 1: 150},
            second_refinement={0: 170, 1: 150},
        )
        poor = self.auction_game(bid=153, cash=160)
        poor_bot = self.make_bot()
        with patch("bots.rl_bot_1.calculate_bid_rounds",
                   return_value=high_rounds):
            self.assertEqual(poor_bot.choose_action(poor), {"type": "pass"})

    def test_auction_uses_real_bid_calculation_without_mutation(self):
        game = self.auction_game(bid=153)
        bot = self.make_bot({0: 0.01, 3: 5.0})
        before = state_fingerprint(game, include_rng=True)
        action = bot.choose_action(game)
        self.assertIn(action["type"], ("bid", "pass"))
        if action["type"] == "bid":
            self.assertEqual(action["amount"], game.auction["bid"] + 10)
            self.assert_legal(game, action)
        self.assertEqual(state_fingerprint(game, include_rng=True), before)

    def test_short_full_game_with_ml_bots_never_returns_illegal_action(self):
        import engine

        path = Path(self.temp.name) / "full_game.json"
        make_model({0: 0.01, 3: 0.5, 15: 0.3}).save(path)
        configs = [
            BotConfig("RL 1", "rl", {"model_path": str(path)}),
            BotConfig("RL 2", "rl", {"model_path": str(path)}),
        ]
        game = engine.Game(
            [config.create(seat, 42) for seat, config in enumerate(configs)],
            seed=42, record=False,
        )
        with patch.object(engine, "ROUND_LIMIT", 2):
            while game.phase != "end":
                from bots.bots import bot_step
                bot_step(game)
        self.assertEqual(game.phase, "end")

    def test_end_phase_and_unknown_phase_raise(self):
        game = make_game(2)
        bot = self.make_bot()
        game.phase = "end"
        with self.assertRaises(ValueError):
            bot.choose_action(game)
        game.phase = "unknown"
        with self.assertRaises(ValueError):
            bot.choose_action(game)


if __name__ == "__main__":
    unittest.main()
