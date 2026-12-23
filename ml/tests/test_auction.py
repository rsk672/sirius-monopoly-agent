import unittest
from unittest.mock import patch

from engine import BOARD, GROUPS, Game, Player
from ml.actions import CannotRaiseFundsError
from ml.auction import (
    AUCTION_BID_STEP,
    FORECAST_MARKUP,
    MIN_AUCTION_BID,
    SCENARIO_BOT_WINS,
    SCENARIO_DIRECT,
    SCENARIO_OPPONENT_WINS,
    auction_bid_order,
    calculate_bid_rounds,
    calculate_max_bids,
    choose_auction_action,
    choose_auction_action_from_model,
    choose_buy_or_auction,
    financial_capacity,
    forecast_auction,
    initial_max_bids,
    refine_max_bids,
    resolve_highest_bidder,
    simulate_acquisition,
)
from ml.features import FEATURE_COUNT
from ml.model import SoftmaxModel
from ml.snapshot import state_fingerprint


def make_game(n=2, cash=1000, seed=7):
    return Game(
        [Player(i, chr(65 + i), cash=cash) for i in range(n)],
        seed=seed,
        record=False,
    )


def fake_features(game, player):
    """Быстрая замена 23 признаков для проверки аукционной логики."""
    values = [0.0] * FEATURE_COUNT
    values[0] = float(player.cash)
    owned = [i for i, owner in enumerate(game.owners) if owner == player.id]
    values[3] = float(len(owned))
    complete = 0
    for indices in GROUPS.values():
        if all(game.owners[i] == player.id for i in indices):
            complete += 1
    values[5] = float(complete)
    return tuple(values)


def make_model(cash_weight=0.01, property_weight=5.0, monopoly_weight=0.0):
    weights = [0.0] * FEATURE_COUNT
    weights[0] = cash_weight
    weights[3] = property_weight
    weights[5] = monopoly_weight
    return SoftmaxModel(
        weights=tuple(weights),
        mean=(0.0,) * FEATURE_COUNT,
        std=(1.0,) * FEATURE_COUNT,
    )


class RecordingModel:
    def __init__(self, inner):
        self.inner = inner
        self.calls = []

    def probabilities(self, vectors):
        self.calls.append([tuple(vector) for vector in vectors])
        return self.inner.probabilities(vectors)


class AuctionBase(unittest.TestCase):
    def setUp(self):
        self.feature_patch = patch(
            "ml.actions.feature_vector", fake_features,
        )
        self.feature_patch.start()

    def tearDown(self):
        self.feature_patch.stop()


class BidIterationTests(AuctionBase):
    def test_three_iterations_initial_refinement_and_second_refinement(self):
        game = make_game(2, cash=1000)
        model = make_model()
        before = state_fingerprint(game, include_rng=True)

        rounds = calculate_bid_rounds(model, game, lot=1)

        self.assertEqual(rounds.initial, {0: 499, 1: 499})
        self.assertEqual(rounds.first_refinement, {0: 989, 1: 989})
        self.assertEqual(rounds.second_refinement, {0: 989, 1: 989})
        self.assertEqual(rounds.final, {0: 989, 1: 989})
        self.assertEqual(calculate_max_bids(model, game, lot=1),
                         rounds.second_refinement)
        self.assertEqual(state_fingerprint(game, include_rng=True), before)

    def test_refinement_uses_previous_snapshot_without_sequential_updates(self):
        game = make_game(3, cash=1000)
        model = make_model()
        previous = {0: 100, 1: 200, 2: 300}
        seen = []

        from ml import auction as auction_module

        original = auction_module.resolve_highest_bidder

        def spy(game_arg, bids, candidates=None):
            seen.append(dict(bids))
            return original(game_arg, bids, candidates)

        with patch("ml.auction.resolve_highest_bidder", side_effect=spy):
            result = refine_max_bids(model, game, previous, lot=1)

        self.assertEqual(len(seen), 3)
        self.assertTrue(all(item == previous for item in seen))
        self.assertEqual(previous, {0: 100, 1: 200, 2: 300})
        self.assertEqual(set(result), {0, 1, 2})

    def test_opponent_monopoly_completion_raises_refined_bid(self):
        game = make_game(2, cash=1000)
        game.owners[3] = 1  # соперник владеет второй улицей группы 0
        model = make_model(property_weight=1.0, monopoly_weight=200.0)

        initial = initial_max_bids(model, game, lot=1)
        first = refine_max_bids(model, game, initial, lot=1)
        final = calculate_max_bids(model, game, lot=1)

        self.assertEqual(initial[0], 99)
        self.assertEqual(first[0], 1000)
        self.assertEqual(final[0], 1000)
        # Угроза монополии соперника заставляет бота платить до предела.
        self.assertGreater(first[0], initial[0])

    def test_no_positive_bid_when_purchase_never_improves_probability(self):
        game = make_game(2, cash=1000)
        model = make_model(property_weight=0.0)
        self.assertEqual(initial_max_bids(model, game, lot=1),
                         {0: 0, 1: 0})

    def test_only_one_willing_player_and_unsold_rounds(self):
        game = make_game(3, cash=1000)
        model = make_model()
        # Если никто из остальных не готов платить минимальную цену,
        # сравнение идёт с лотом, оставшимся свободным.
        previous = {0: 0, 1: 0, 2: 0}
        self.assertEqual(
            refine_max_bids(model, game, previous, lot=1),
            initial_max_bids(model, game, lot=1),
        )

        forecast = forecast_auction(
            model, game, bot_id=0, lot=1,
            max_bids={0: 0, 1: 100, 2: 0},
        )
        self.assertEqual(forecast.opponent_wins_auction.buyer_id, 1)
        self.assertEqual(forecast.opponent_wins_auction.price,
                         MIN_AUCTION_BID)
        self.assertTrue(forecast.opponent_wins_auction.valid)
        self.assertFalse(forecast.bot_wins_auction.valid)
        self.assertEqual(forecast.bot_wins_auction.reason,
                         "price_above_own_max_bid")


class FinancialCapacityTests(AuctionBase):
    def test_max_bid_and_purchase_use_legal_funding_up_to_capacity(self):
        game = make_game(2, cash=1000)
        player = game.players[0]
        player.cash = 0
        game.owners[5] = 0  # станция с залогом 100
        model = make_model()
        before = state_fingerprint(game, include_rng=True)

        self.assertEqual(financial_capacity(game, player), 100)
        bids = initial_max_bids(model, game, lot=1)
        self.assertLessEqual(bids[0], 100)
        self.assertEqual(bids[0], 100)

        clone = simulate_acquisition(model, game, 0, 1, 60)
        self.assertTrue(clone.mortgaged[5])
        self.assertEqual(clone.owners[1], 0)
        self.assertEqual(clone.players[0].cash, 40)
        self.assertEqual(game.owners[1], -1)
        self.assertFalse(game.mortgaged[5])
        self.assertEqual(game.players[0].cash, 0)
        self.assertEqual(state_fingerprint(game, include_rng=True), before)

        with self.assertRaises(CannotRaiseFundsError):
            simulate_acquisition(model, game, 0, 1, 101)

    def test_direct_purchase_unavailable_without_money_or_assets(self):
        game = make_game(2, cash=1000)
        game.players[0].cash = 10
        game.phase = "buy"
        game.players[0].pos = 1
        model = make_model()
        forecast = forecast_auction(
            model, game, bot_id=0, max_bids={0: 0, 1: 0},
        )
        self.assertFalse(forecast.direct_purchase.valid)
        self.assertEqual(forecast.direct_purchase.reason,
                         "insufficient_funds")
        self.assertEqual(forecast.chosen_action, {"type": "auction"})


class ForecastTests(AuctionBase):
    def test_direct_purchase_selected_when_best_of_three_states(self):
        game = make_game(2, cash=1000)
        game.phase = "buy"
        game.active = 0
        game.players[0].pos = 1
        model = make_model()

        forecast = forecast_auction(
            model, game, bot_id=0, max_bids={0: 989, 1: 100},
        )

        self.assertEqual(forecast.lot, 1)
        self.assertEqual(forecast.bank_price, 60)
        self.assertEqual(forecast.direct_purchase.buyer_id, 0)
        self.assertEqual(forecast.direct_purchase.price, 60)
        self.assertTrue(forecast.direct_purchase.valid)

        self.assertEqual(forecast.bot_wins_auction.buyer_id, 0)
        self.assertEqual(forecast.bot_wins_auction.price,
                         100 + FORECAST_MARKUP)
        self.assertTrue(forecast.bot_wins_auction.valid)

        self.assertEqual(forecast.opponent_wins_auction.buyer_id, 1)
        self.assertEqual(forecast.opponent_wins_auction.price, 100)
        self.assertTrue(forecast.opponent_wins_auction.valid)

        self.assertEqual(forecast.chosen_strategy, SCENARIO_DIRECT)
        self.assertEqual(forecast.chosen_action, {"type": "buy"})
        self.assertGreater(
            forecast.direct_purchase.probability,
            forecast.bot_wins_auction.probability,
        )

    def test_auction_selected_when_winning_bid_is_cheaper_than_bank_price(self):
        game = make_game(2, cash=1000)
        game.phase = "buy"
        game.players[0].pos = 1
        model = make_model()

        forecast = forecast_auction(
            model, game, bot_id=0, max_bids={0: 989, 1: 20},
        )

        self.assertEqual(forecast.bot_wins_auction.price,
                         20 + FORECAST_MARKUP)
        self.assertEqual(forecast.opponent_wins_auction.price, 20)
        self.assertTrue(forecast.bot_wins_auction.valid)
        self.assertGreater(
            forecast.bot_wins_auction.probability,
            forecast.direct_purchase.probability,
        )
        self.assertEqual(forecast.chosen_strategy, "auction")
        self.assertEqual(forecast.chosen_action, {"type": "auction"})
        self.assertEqual(
            choose_buy_or_auction(
                model, game, bot_id=0, max_bids={0: 989, 1: 20},
            ),
            {"type": "auction"},
        )

    def test_bot_win_requires_own_max_bid_and_no_opponents_min_price(self):
        game = make_game(2, cash=1000)
        model = make_model()
        forecast = forecast_auction(
            model, game, bot_id=0, lot=1, max_bids={0: 100, 1: 0},
        )
        self.assertTrue(forecast.bot_wins_auction.valid)
        self.assertEqual(forecast.bot_wins_auction.price,
                         MIN_AUCTION_BID)
        self.assertFalse(forecast.opponent_wins_auction.valid)
        self.assertEqual(forecast.opponent_wins_auction.reason,
                         "no_capable_opponent")

        low_own = forecast_auction(
            model, game, bot_id=0, lot=1, max_bids={0: 5, 1: 0},
        )
        self.assertFalse(low_own.bot_wins_auction.valid)
        self.assertEqual(low_own.bot_wins_auction.reason,
                         "price_above_own_max_bid")

    def test_bot_win_invalid_if_strongest_opponent_markup_above_own_max(self):
        game = make_game(2, cash=1000)
        model = make_model()
        forecast = forecast_auction(
            model, game, bot_id=0, lot=1, max_bids={0: 50, 1: 100},
        )
        self.assertFalse(forecast.bot_wins_auction.valid)
        self.assertEqual(forecast.bot_wins_auction.price, 105)
        self.assertEqual(forecast.bot_wins_auction.reason,
                         "price_above_own_max_bid")
        self.assertEqual(forecast.opponent_wins_auction.buyer_id, 1)
        self.assertEqual(forecast.opponent_wins_auction.price, 55)

    def test_opponent_price_uses_second_max_and_caps_at_winner_bid(self):
        game = make_game(3, cash=1000)
        model = make_model()
        forecast = forecast_auction(
            model, game, bot_id=0, lot=1,
            max_bids={0: 100, 1: 200, 2: 150},
        )
        self.assertEqual(forecast.opponent_wins_auction.buyer_id, 1)
        self.assertEqual(forecast.opponent_wins_auction.price,
                         150 + FORECAST_MARKUP)

        capped = forecast_auction(
            model, game, bot_id=0, lot=1,
            max_bids={0: 100, 1: 102, 2: 0},
        )
        self.assertEqual(capped.opponent_wins_auction.buyer_id, 1)
        self.assertEqual(capped.opponent_wins_auction.price, 102)

    def test_equal_max_bids_use_engine_bid_order_and_tie_price(self):
        game = make_game(3, cash=1000)
        game.phase = "buy"
        game.active = 0
        game.players[0].pos = 1
        model = make_model()

        self.assertEqual(auction_bid_order(game), [1, 2, 0])
        self.assertEqual(
            resolve_highest_bidder(game, {0: 100, 1: 100, 2: 100}),
            1,
        )

        forecast = forecast_auction(
            model, game, bot_id=0,
            max_bids={0: 100, 1: 100, 2: 100},
        )
        self.assertEqual(forecast.opponent_wins_auction.buyer_id, 1)
        self.assertEqual(forecast.opponent_wins_auction.price, 100)

        game.phase = "auction"
        game.auction = dict(
            lot=1, bid=0, leader=-1, next=2,
            dropped=[False, False, False],
        )
        self.assertEqual(auction_bid_order(game), [2, 0, 1])
        self.assertEqual(
            resolve_highest_bidder(game, {0: 100, 1: 100, 2: 100}),
            2,
        )

    def test_forecast_recomputes_features_for_all_active_players(self):
        game = make_game(3, cash=1000)
        game.players[2].out = True
        model = RecordingModel(make_model())
        game.phase = "buy"
        game.players[0].pos = 1
        before = state_fingerprint(game, include_rng=True)

        forecast = forecast_auction(
            model, game, bot_id=0, max_bids={0: 989, 1: 100, 2: 999},
        )

        self.assertTrue(model.calls)
        self.assertTrue(all(len(call) == 2 for call in model.calls))
        self.assertTrue(all(len(vector) == FEATURE_COUNT
                            for call in model.calls for vector in call))
        self.assertEqual(state_fingerprint(game, include_rng=True), before)
        self.assertTrue(forecast.direct_purchase.valid)

    def test_default_max_bids_calculation_in_forecast(self):
        game = make_game(2, cash=1000)
        game.phase = "buy"
        game.players[0].pos = 1
        model = make_model()
        forecast = forecast_auction(model, game, bot_id=0)
        self.assertEqual(forecast.max_bids, {0: 989, 1: 989})
        self.assertEqual(forecast.lot, 1)
        self.assertIn(forecast.chosen_action,
                      ({"type": "buy"}, {"type": "auction"}))


class ActualBiddingTests(AuctionBase):
    def auction_game(self, bid=153, cash=1000, next_player=0):
        game = make_game(2, cash=cash)
        game.phase = "auction"
        game.auction = dict(
            lot=1, bid=bid, leader=1 - next_player, next=next_player,
            dropped=[False, False],
        )
        return game

    def test_next_bid_is_previous_plus_ten_preserving_last_digit(self):
        game = self.auction_game(bid=153, next_player=0)
        self.assertEqual(
            choose_auction_action(game, max_bid=163),
            {"type": "bid", "amount": 163},
        )
        self.assertEqual(
            choose_auction_action(game, max_bid=1000),
            {"type": "bid", "amount": 163},
        )
        # Следующая ставка выше предела — пас.
        self.assertEqual(
            choose_auction_action(game, max_bid=162),
            {"type": "pass"},
        )
        # Равенство предела допустимо.
        self.assertEqual(
            choose_auction_action(game, max_bid=163, step=10),
            {"type": "bid", "amount": 163},
        )
        self.assertEqual(AUCTION_BID_STEP, 10)

    def test_first_bid_from_zero_is_minimum_and_cash_limited(self):
        game = self.auction_game(bid=0, next_player=0)
        self.assertEqual(
            choose_auction_action(game, max_bid=MIN_AUCTION_BID),
            {"type": "bid", "amount": MIN_AUCTION_BID},
        )
        poor = self.auction_game(bid=153, cash=160, next_player=0)
        self.assertEqual(
            choose_auction_action(poor, max_bid=1000),
            {"type": "pass"},
        )

    def test_bid_action_is_legal_in_engine(self):
        game = self.auction_game(bid=153, next_player=0)
        action = choose_auction_action(game, max_bid=163)
        clone = Game(
            [Player(i, chr(65 + i), cash=1000) for i in range(2)],
            record=False,
        )
        clone.__dict__.update(game.__dict__)
        self.assertTrue(clone.apply(action))
        self.assertEqual(clone.auction["bid"], 163)
        self.assertEqual(clone.auction["leader"], 0)

    def test_invalid_auction_action_arguments(self):
        game = make_game(2)
        with self.assertRaises(ValueError):
            choose_auction_action(game, 100)
        auction_game = self.auction_game()
        with self.assertRaises(ValueError):
            choose_auction_action(auction_game, -1)
        with self.assertRaises(ValueError):
            choose_auction_action(auction_game, 100, step=0)
        with self.assertRaises(ValueError):
            choose_auction_action(auction_game, 100, player_id=1)

    def test_choose_auction_action_from_model_calculates_limit(self):
        game = self.auction_game(bid=153, next_player=0)
        model = make_model()
        rounds = calculate_bid_rounds(model, game, lot=1)
        self.assertGreaterEqual(rounds.final[0], 163)
        self.assertEqual(
            choose_auction_action_from_model(model, game),
            {"type": "bid", "amount": 163},
        )

        high = self.auction_game(bid=999, next_player=0)
        # Максимальная ставка по модели меньше следующей ставки 1009.
        self.assertEqual(
            choose_auction_action_from_model(model, high),
            {"type": "pass"},
        )


if __name__ == "__main__":
    unittest.main()
