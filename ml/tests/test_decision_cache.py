"""Проверки ускоренной оценки на настоящей модели и настоящих признаках."""
from copy import copy
from unittest import TestCase

from bots.bots import BotConfig
from engine import Game
from ml.actions import win_probability
from ml.forecast import forecast_features
from ml.snapshot import copy_game, state_fingerprint


class DecisionCacheTests(TestCase):
    def test_probabilities_match_with_different_positions_and_prices(self):
        for size in (2, 3, 4):
            players = [BotConfig(str(i), "rl", {}).create(i, 42) for i in range(size)]
            game = Game(players, 42, record=False)
            model = players[0].strategy.model
            cache = {}
            game.owners[1] = game.owners[3] = 1
            for phase, doubles, price in (("buy", 0, 60), ("buy", 0, 93),
                                          ("roll", 1, 150), ("roll", 2, 160)):
                game.phase, game.doubles = phase, doubles
                players[0].cash = 1500 - price
                game.levels[1] = doubles
                players[1].pos = 10
                players[1].jail = doubles
                if size > 2:
                    players[2].out = doubles == 2
                fast = copy(game)
                fast._ml_cache = cache
                for p in players:
                    self.assertEqual(forecast_features(game, p), forecast_features(fast, p))
                    self.assertEqual(win_probability(model, game, p.id),
                                     win_probability(model, fast, p.id))

    def test_simulation_is_isolated(self):
        game = Game([BotConfig(str(i), "rl", {}).create(i, 5) for i in range(4)], 5)
        before = state_fingerprint(game, include_rng=True)
        fast = copy(game)
        fast._ml_cache = {}
        probe = copy_game(fast)
        self.assertTrue(probe.apply({"type": "roll"}))
        self.assertEqual(state_fingerprint(game, include_rng=True), before)
        self.assertFalse(hasattr(game, "_ml_cache"))

    def test_skip_forecast_only_for_zero_weights(self):
        from unittest.mock import patch

        from ml.features import FEATURE_COUNT, FORECAST_INDICES
        from ml.model import SoftmaxModel

        players = [BotConfig(str(i), "rl", {}).create(i, 42) for i in range(2)]
        game = Game(players, 42, record=False)
        game._ml_cache = {}
        weights = [0.] * FEATURE_COUNT
        weights[0] = 0.01
        players[0].cash += 10

        def model():
            return SoftmaxModel(weights=tuple(weights), mean=(0.,) * FEATURE_COUNT,
                                std=(1.,) * FEATURE_COUNT,
                                metadata={"model_version": "four_players_20"})

        with patch("ml.forecast.forecast_features", wraps=forecast_features) as forecast:
            trained = model()
            p = win_probability(trained, game, 0)
            forecast.assert_not_called()
            self.assertGreater(p, 0.5)
            weights[FORECAST_INDICES[0]] = 0.01
            win_probability(model(), game, 0)
            forecast.assert_called()
