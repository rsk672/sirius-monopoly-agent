from collections import defaultdict
from contextlib import contextmanager
import math
import unittest
from unittest.mock import patch

from engine import (
    BOARD, CHANCE_CARDS, CHEST_CARDS, STATIONS, UTILITIES,
    Game, Player,
)
from ml import forecast
from ml.features import active_players, rent_value
from ml.forecast import (
    _forecast_schedule,
    _resolve_profile,
    forecast_features,
    movement_profile,
    turn_outcomes,
)


# Карточка без перемещения и без денежного эффекта: распознаётся как
# денежная ветка, но даёт нулевой эффект.
NOOP_POOL = (({"title": "noop", "gain": 0}, 1.0),)


def make_game(n=2, seed=1):
    return Game([Player(i, chr(65 + i)) for i in range(n)], seed=seed)


def single_pool(card):
    return ((card, 1.0),)


@contextmanager
def card_pools(chance=NOOP_POOL, chest=NOOP_POOL):
    """Подменить колоды и очистить кэши профилей на время теста."""
    with patch.object(forecast, "CHANCE_POOL", chance), \
            patch.object(forecast, "CHEST_POOL", chest):
        forecast._resolve_profile.cache_clear()
        forecast.movement_profile.cache_clear()
        try:
            yield
        finally:
            forecast._resolve_profile.cache_clear()
            forecast.movement_profile.cache_clear()


def total_visits(profile):
    return (sum(profile.normal_visits)
            + sum(profile.station_card_visits)
            + sum(profile.utility_card_visits))


def bank_cash(profile):
    """Проходы «Вперёд», налоги и штрафы тюрьмы без аренды и карточек."""
    return (200 * profile.go_passes
            - 200 * profile.normal_visits[4]
            - 100 * profile.normal_visits[38]
            - 50 * profile.jail_payments)


# ---------------------------------------------------------------------------
# Эталонная наивная реализация для прямого сравнения с оптимизированной.
# ---------------------------------------------------------------------------

def _naive_pool(deck):
    total = sum(card.get("weight", 1) for card in deck)
    return tuple((card, card.get("weight", 1) / total) for card in deck)


NAIVE_CHANCE_POOL = _naive_pool(CHANCE_CARDS)
NAIVE_CHEST_POOL = _naive_pool(CHEST_CARDS)


def _naive_zero_cash(game):
    return [0.0] * len(game.players)


def _naive_rent_for_landing(game, index, card):
    if card and card.get("utility"):
        return 10 * 7
    rent = rent_value(index, game.owners, game.levels, game.mortgaged,
                      dice_sum=7)
    if card and card.get("station"):
        rent *= 2
    return rent


def _naive_resolve_landing(game, player, pos, card=None, depth=0):
    pos %= len(BOARD)
    tile = BOARD[pos]
    zero = _naive_zero_cash(game)
    if tile.kind == "go_to_jail":
        return [(10, 3, tuple(zero), True, 1.0)]
    if tile.kind in ("lot", "station", "utility"):
        owner = game.owners[pos]
        if owner < 0 or game.mortgaged[pos]:
            return [(pos, 0, tuple(zero), False, 1.0)]
        if owner != player.id:
            rent = _naive_rent_for_landing(game, pos, card)
            cash = list(zero)
            cash[player.id] -= rent
            cash[owner] += rent
            zero = cash
        return [(pos, 0, tuple(zero), False, 1.0)]
    if tile.kind == "tax":
        cash = list(zero)
        cash[player.id] -= tile.price
        return [(pos, 0, tuple(cash), False, 1.0)]
    if tile.kind in ("chance", "chest"):
        if depth > 8:
            return [(pos, 0, tuple(zero), False, 1.0)]
        pool = NAIVE_CHANCE_POOL if tile.kind == "chance" else NAIVE_CHEST_POOL
        outcomes = []
        for drawn, probability in pool:
            for outcome in _naive_resolve_card(game, player, pos, drawn,
                                               depth):
                outcomes.append((
                    outcome[0], outcome[1], outcome[2], outcome[3],
                    outcome[4] * probability,
                ))
        return outcomes
    return [(pos, 0, tuple(zero), False, 1.0)]


def _naive_resolve_card(game, player, pos, card, depth):
    zero = _naive_zero_cash(game)
    if card.get("jail"):
        return [(10, 3, tuple(zero), True, 1.0)]
    if card.get("token"):
        return [(pos, 0, tuple(zero), False, 1.0)]
    if "each" in card:
        amount = card["each"]
        cash = list(zero)
        others = [p for p in active_players(game) if p.id != player.id]
        cash[player.id] += amount * len(others)
        for other in others:
            cash[other.id] -= amount
        return [(pos, 0, tuple(cash), False, 1.0)]
    if "repair" in card:
        cash = list(zero)
        cash[player.id] -= sum(
            count * rate
            for count, rate in zip(game.buildings(player.id),
                                   card["repair"])
        )
        return [(pos, 0, tuple(cash), False, 1.0)]
    if "gain" in card:
        cash = list(zero)
        cash[player.id] += card["gain"]
        return [(pos, 0, tuple(cash), False, 1.0)]

    if card.get("back"):
        target = pos - 3
    elif "move" in card:
        target = card["move"]
    else:
        stops = STATIONS if card.get("station") else UTILITIES
        target = next((i for i in stops if i > pos), stops[0])
    crossed_go = target < pos and not card.get("back")
    outcomes = []
    for outcome in _naive_resolve_landing(game, player, target, card,
                                           depth + 1):
        cash = list(outcome[2])
        if crossed_go:
            cash[player.id] += 200
        outcomes.append((outcome[0], outcome[1], tuple(cash),
                         outcome[3], outcome[4]))
    return outcomes


def _naive_turn_outcomes(game, player, *, start_pos, start_jail=0,
                         start_doubles=0):
    end_distribution = defaultdict(float)
    expected = _naive_zero_cash(game)
    stack = [(start_pos, start_jail, start_doubles, 1.0)]

    def accumulate(cash, probability):
        for i, amount in enumerate(cash):
            expected[i] += amount * probability

    while stack:
        pos, jail, doubles, probability = stack.pop()
        if jail > 0:
            for first in range(1, 7):
                for second in range(1, 7):
                    p = probability / 36
                    is_double = first == second
                    distance = first + second
                    if is_double:
                        landing = (pos + distance) % len(BOARD)
                        go = 200 if pos + distance >= len(BOARD) else 0
                        for outcome in _naive_resolve_landing(
                                game, player, landing):
                            q = p * outcome[4]
                            cash = list(outcome[2])
                            cash[player.id] += go
                            accumulate(cash, q)
                            end_distribution[(outcome[0], outcome[1])] += q
                    elif jail > 1:
                        end_distribution[(pos, jail - 1)] += p
                    else:
                        landing = (pos + distance) % len(BOARD)
                        go = 200 if pos + distance >= len(BOARD) else 0
                        for outcome in _naive_resolve_landing(
                                game, player, landing):
                            q = p * outcome[4]
                            cash = list(outcome[2])
                            cash[player.id] += go - 50
                            accumulate(cash, q)
                            end_distribution[(outcome[0], outcome[1])] += q
            continue

        for first in range(1, 7):
            for second in range(1, 7):
                p = probability / 36
                is_double = first == second
                next_doubles = doubles + 1
                if is_double and next_doubles == 3:
                    end_distribution[(10, 3)] += p
                    continue
                distance = first + second
                landing = (pos + distance) % len(BOARD)
                go = 200 if pos + distance >= len(BOARD) else 0
                for outcome in _naive_resolve_landing(
                        game, player, landing):
                    q = p * outcome[4]
                    cash = list(outcome[2])
                    cash[player.id] += go
                    accumulate(cash, q)
                    if outcome[3]:
                        end_distribution[(outcome[0], outcome[1])] += q
                    elif is_double:
                        stack.append((outcome[0], outcome[1],
                                      next_doubles, q))
                    else:
                        end_distribution[(outcome[0], outcome[1])] += q
    return dict(end_distribution), tuple(expected)


class MovementProfileTests(unittest.TestCase):
    def test_end_distribution_sums_to_one_for_basic_states(self):
        for pos in (0, 7, 20, 36):
            for jail in (0, 1, 2, 3):
                profile = movement_profile(pos, jail, 0)
                total = sum(probability for _, probability in
                            profile.end_distribution)
                self.assertAlmostEqual(total, 1.0, places=9)

    def test_normal_turn_expected_landings_with_doubles(self):
        # Без эффектов карточек число посещений за ход:
        # 1 + P(первый дубль) + P(два дубля) * P(третий бросок не дубль).
        with card_pools():
            profile = movement_profile(0, 0, 0)
            expected = 1 + 1 / 6 + (1 / 36) * (5 / 6)
            self.assertAlmostEqual(total_visits(profile), expected, places=9)

    def test_third_roll_after_two_doubles(self):
        with card_pools():
            profile = movement_profile(0, 0, 2)
            end = dict(profile.end_distribution)
            self.assertAlmostEqual(end[(10, 3)], 1 / 6, places=9)
            # При дубле на третьем броске перемещения нет, иначе один заход.
            self.assertAlmostEqual(total_visits(profile), 5 / 6, places=9)

    def test_jail_attempts(self):
        with card_pools():
            three = movement_profile(10, 3, 0)
            two = movement_profile(10, 2, 0)
            one = movement_profile(10, 1, 0)

            self.assertAlmostEqual(dict(three.end_distribution)[(10, 2)],
                                   5 / 6, places=9)
            self.assertAlmostEqual(total_visits(three), 1 / 6, places=9)
            self.assertAlmostEqual(dict(two.end_distribution)[(10, 1)],
                                   5 / 6, places=9)
            self.assertAlmostEqual(total_visits(two), 1 / 6, places=9)
            # На последней попытке игрок всегда выходит: дублем или за 50.
            self.assertNotIn((10, 0), dict(one.end_distribution))
            self.assertAlmostEqual(total_visits(one), 1.0, places=9)

    def test_go_pass_on_wrap(self):
        with card_pools():
            profile = movement_profile(38, 0, 0)
            self.assertAlmostEqual(profile.go_passes, 1.0, places=9)

    def test_card_move_back_station_utility_and_jail_metrics(self):
        with card_pools(chance=single_pool({"title": "move", "move": 0})):
            outcome = _resolve_profile(7, "normal", 0)[0]
            self.assertEqual(outcome.pos, 0)
            self.assertEqual(outcome.metrics.normal, {7: 1, 0: 1})
            self.assertEqual(outcome.metrics.go_passes, 1)
            self.assertEqual(outcome.metrics.chance_draws, 1)

        with card_pools(chance=single_pool({"title": "back", "back": True})):
            outcome = _resolve_profile(22, "normal", 0)[0]
            self.assertEqual(outcome.pos, 19)
            self.assertEqual(outcome.metrics.normal, {22: 1, 19: 1})
            self.assertEqual(outcome.metrics.go_passes, 0)

        with card_pools(chance=single_pool({"title": "station",
                                            "station": True})):
            outcome = _resolve_profile(7, "normal", 0)[0]
            self.assertEqual(outcome.pos, 15)
            self.assertEqual(outcome.metrics.normal, {7: 1})
            self.assertEqual(outcome.metrics.station, {15: 1})
            self.assertEqual(outcome.metrics.go_passes, 0)

        with card_pools(chance=single_pool({"title": "utility",
                                            "utility": True})):
            outcome = _resolve_profile(22, "normal", 0)[0]
            self.assertEqual(outcome.pos, 28)
            self.assertEqual(outcome.metrics.normal, {22: 1})
            self.assertEqual(outcome.metrics.utility, {28: 1})
            self.assertEqual(outcome.metrics.go_passes, 0)

        with card_pools(chance=single_pool({"title": "jail",
                                            "jail": True})):
            outcome = _resolve_profile(7, "normal", 0)[0]
            self.assertEqual((outcome.pos, outcome.jail, outcome.jailed),
                             (10, 3, True))


class TurnCashTests(unittest.TestCase):
    def test_go_and_taxes_without_cards(self):
        with card_pools():
            game = make_game()
            profile = movement_profile(38, 0, 0)
            _, cash = turn_outcomes(game, game.players[0], start_pos=38)
            self.assertAlmostEqual(cash[0], bank_cash(profile), places=9)
            self.assertAlmostEqual(cash[1], 0.0, places=9)

    def test_rent_transfer_and_monopoly(self):
        with card_pools():
            profile = movement_profile(39, 0, 0)
            base_game = make_game()
            _, base_cash = turn_outcomes(base_game, base_game.players[0],
                                         start_pos=39)

            game = make_game()
            game.owners[1] = 1
            _, cash = turn_outcomes(game, game.players[0], start_pos=39)
            rent = profile.normal_visits[1] * BOARD[1].base
            self.assertAlmostEqual(base_cash[0] - cash[0], rent, places=9)
            self.assertAlmostEqual(cash[1] - base_cash[1], rent, places=9)

            monopoly = make_game()
            monopoly.owners[1] = monopoly.owners[3] = 1
            monopoly.levels[1] = 2
            _, monopoly_cash = turn_outcomes(
                monopoly, monopoly.players[0], start_pos=39)
            expected = (
                profile.normal_visits[1] * BOARD[1].rents[2]
                + profile.normal_visits[3] * 2 * BOARD[3].base
            )
            self.assertAlmostEqual(base_cash[0] - monopoly_cash[0],
                                   expected, places=9)

    def test_station_card_rent_is_doubled(self):
        with card_pools(chance=single_pool({"title": "station",
                                            "station": True}),
                        chest=NOOP_POOL):
            profile = movement_profile(5, 0, 0)
            base_game = make_game()
            _, base_cash = turn_outcomes(base_game, base_game.players[0],
                                         start_pos=5)
            game = make_game()
            game.owners[15] = 1
            _, cash = turn_outcomes(game, game.players[0], start_pos=5)
            # Одна станция у владельца даёт базовую аренду 25, карточка — 50.
            expected = (profile.normal_visits[15] * 25
                        + profile.station_card_visits[15] * 2 * 25)
            self.assertAlmostEqual(base_cash[0] - cash[0], expected,
                                   places=9)
            self.assertAlmostEqual(cash[1] - base_cash[1], expected,
                                   places=9)

    def test_utility_card_uses_seven_as_dice_sum(self):
        with card_pools(chance=single_pool({"title": "utility",
                                            "utility": True}),
                        chest=NOOP_POOL):
            profile = movement_profile(5, 0, 0)
            base_game = make_game()
            _, base_cash = turn_outcomes(base_game, base_game.players[0],
                                         start_pos=5)
            game = make_game()
            game.owners[12] = 1
            _, cash = turn_outcomes(game, game.players[0], start_pos=5)
            expected = (profile.normal_visits[12] * 4 * 7
                        + profile.utility_card_visits[12] * 10 * 7)
            self.assertAlmostEqual(base_cash[0] - cash[0], expected,
                                   places=9)

    def test_gain_card_direct_cash(self):
        card = {"title": "gain", "gain": 150}
        with card_pools(chance=single_pool(card), chest=single_pool(card)):
            game = make_game()
            profile = movement_profile(5, 0, 0)
            _, cash = turn_outcomes(game, game.players[0], start_pos=5)
            draws = profile.chance_draws + profile.chest_draws
            self.assertAlmostEqual(
                cash[0], bank_cash(profile) + 150 * draws, places=9)
            self.assertAlmostEqual(cash[1], 0.0, places=9)

    def test_each_card_transfers_between_players(self):
        card = {"title": "each", "each": -50}
        with card_pools(chance=single_pool(card), chest=single_pool(card)):
            game = make_game(n=3)
            profile = movement_profile(5, 0, 0)
            _, cash = turn_outcomes(game, game.players[0], start_pos=5)
            draws = profile.chance_draws + profile.chest_draws
            self.assertAlmostEqual(
                cash[0], bank_cash(profile) - 50 * 2 * draws, places=9)
            self.assertAlmostEqual(cash[1], 50 * draws, places=9)
            self.assertAlmostEqual(cash[2], 50 * draws, places=9)

    def test_repair_card_uses_houses_and_hotels(self):
        card = {"title": "repair", "repair": [25, 100]}
        with card_pools(chance=single_pool(card), chest=single_pool(card)):
            game = make_game()
            game.owners[1] = game.owners[3] = 0
            game.levels[1] = 5  # отель
            game.levels[3] = 2  # два дома
            profile = movement_profile(5, 0, 0)
            _, cash = turn_outcomes(game, game.players[0], start_pos=5)
            draws = profile.chance_draws + profile.chest_draws
            cost = 2 * 25 + 1 * 100
            self.assertAlmostEqual(
                cash[0], bank_cash(profile) - cost * draws, places=9)

    def test_jail_card_sends_to_jail(self):
        card = {"title": "jail", "jail": True}
        with card_pools(chance=single_pool(card), chest=single_pool(card)):
            game = make_game()
            end, _ = turn_outcomes(game, game.players[0], start_pos=5)
            self.assertIn((10, 3), end)
            self.assertAlmostEqual(sum(end.values()), 1.0, places=9)

    def test_jail_third_failure_pays_fifty(self):
        with card_pools():
            game = make_game()
            profile = movement_profile(10, 1, 0)
            self.assertAlmostEqual(profile.jail_payments, 5 / 6, places=9)
            _, cash = turn_outcomes(game, game.players[0], start_pos=10,
                                    start_jail=1)
            self.assertAlmostEqual(cash[0], bank_cash(profile), places=9)


class NaiveEquivalenceTests(unittest.TestCase):
    def test_optimized_matches_naive_reference(self):
        game = make_game(n=3)
        game.owners[1] = game.owners[3] = 0
        game.levels[1] = 2
        game.owners[5] = game.owners[15] = 1
        game.owners[12] = 1
        game.owners[11] = 1
        game.mortgaged[11] = True
        game.owners[21] = 2
        game.levels[21] = 5
        # Получение карт освобождения в прогнозе не учитывается.
        game.players[1].tokens = ["Шанс"]

        states = (
            (0, 0, 0),
            (5, 0, 0),
            (7, 0, 0),
            (20, 0, 0),
            (38, 0, 0),
            (10, 1, 0),
            (10, 2, 0),
            (10, 3, 0),
            (3, 0, 1),
            (20, 0, 2),
        )
        player = game.players[0]
        for start_pos, start_jail, start_doubles in states:
            with self.subTest(pos=start_pos, jail=start_jail,
                              doubles=start_doubles):
                naive_dist, naive_cash = _naive_turn_outcomes(
                    game, player, start_pos=start_pos,
                    start_jail=start_jail, start_doubles=start_doubles,
                )
                opt_dist, opt_cash = turn_outcomes(
                    game, player, start_pos=start_pos,
                    start_jail=start_jail, start_doubles=start_doubles,
                )
                for key in set(naive_dist) | set(opt_dist):
                    self.assertAlmostEqual(
                        opt_dist.get(key, 0.0), naive_dist.get(key, 0.0),
                        places=12,
                    )
                for index in range(len(game.players)):
                    self.assertAlmostEqual(
                        opt_cash[index], naive_cash[index], places=9,
                    )


class ScheduleTests(unittest.TestCase):
    def test_roll_schedule_includes_unfinished_active_turn(self):
        game = make_game(n=3)
        self.assertEqual(
            _forecast_schedule(game, 1),
            [(0, 0), (1, 0), (2, 0), (0, 0),
             (1, 0), (2, 0), (0, 0), (1, 0)],
        )

    def test_buy_phase_with_double_gives_active_extra_roll(self):
        game = make_game(n=3)
        game.phase = "buy"
        game.doubles = 1
        self.assertEqual(
            _forecast_schedule(game, 1),
            [(0, 1), (1, 0), (2, 0), (0, 0),
             (1, 0), (2, 0), (0, 0), (1, 0)],
        )

    def test_buy_phase_without_double_starts_from_next_player(self):
        game = make_game(n=3)
        game.phase = "buy"
        game.doubles = 0
        self.assertEqual(
            _forecast_schedule(game, 1),
            [(1, 0), (2, 0), (0, 0), (1, 0),
             (2, 0), (0, 0), (1, 0)],
        )

    def test_out_player_is_skipped_in_order(self):
        game = make_game(n=3)
        game.players[1].out = True
        active = [p.id for p in game.players if not p.out]
        self.assertEqual(active, [0, 2])
        schedule = _forecast_schedule(game, 0)
        self.assertEqual([player for player, _ in schedule],
                         [0, 2, 0, 2, 0])

    def test_out_active_with_double_falls_back_to_next_player(self):
        # Дубль не должен возвращать ход выбывшему активному игроку.
        game = make_game(n=3)
        game.phase = "debt"
        game.doubles = 1
        game.players[game.active].out = True
        schedule = _forecast_schedule(game, 2)
        self.assertTrue(all(player != game.active for player, _ in schedule))


class ForecastFeaturesTests(unittest.TestCase):
    def test_forecast_cumulative_and_calls_use_schedule(self):
        game = make_game(n=3)
        calls = []

        def fake_turn_outcomes(game, player, *, start_pos=None,
                               start_jail=None, start_doubles=0):
            calls.append((player.id, start_pos, start_jail, start_doubles))
            cash = [0.0] * len(game.players)
            cash[player.id] = 1.0
            return {(start_pos, start_jail): 1.0}, tuple(cash)

        with patch.object(forecast, "turn_outcomes", new=fake_turn_outcomes):
            result = forecast_features(game, game.players[1])
        self.assertEqual(result, (1.0, 2.0, 3.0))
        self.assertEqual(len(calls), 8)
        self.assertEqual([call[0] for call in calls],
                         [0, 1, 2, 0, 1, 2, 0, 1])

    def test_forecast_uses_extra_roll_doubles_in_buy_phase(self):
        game = make_game(n=3)
        game.phase = "buy"
        game.doubles = 1
        calls = []

        def fake_turn_outcomes(game, player, *, start_pos=None,
                               start_jail=None, start_doubles=0):
            calls.append((player.id, start_doubles))
            cash = [0.0] * len(game.players)
            cash[player.id] = 1.0
            return {(start_pos, start_jail): 1.0}, tuple(cash)

        with patch.object(forecast, "turn_outcomes", new=fake_turn_outcomes):
            forecast_features(game, game.players[1])
        self.assertEqual(calls[0], (0, 1))
        self.assertEqual(calls[1], (1, 0))
        self.assertEqual(len(calls), 8)

    def test_inactive_or_finished_player_returns_zeros(self):
        game = make_game(n=3)
        game.players[1].out = True
        self.assertEqual(forecast_features(game, game.players[1]),
                         (0.0, 0.0, 0.0))
        game.phase = "end"
        self.assertEqual(forecast_features(game, game.players[0]),
                         (0.0, 0.0, 0.0))

    def test_real_forecast_works_for_two_three_four_players(self):
        for n in (2, 3, 4):
            game = make_game(n=n)
            for player in game.players:
                result = forecast_features(game, player)
                self.assertEqual(len(result), 3)
                self.assertTrue(all(math.isfinite(value)
                                    for value in result))


if __name__ == "__main__":
    unittest.main()
