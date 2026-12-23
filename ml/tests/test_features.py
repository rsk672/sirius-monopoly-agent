import unittest

from engine import BOARD
from engine import Game, Player
from ml.features import (
    FEATURE_COUNT,
    FEATURE_NAMES,
    PROPERTY_INDICES,
    SIMPLE_FEATURE_NAMES,
    building_sale_value,
    current_rent,
    full_liquidation_reserve,
    group_complete,
    is_mortgageable_now,
    mortgage_redeem_cost,
    mortgage_reserve,
    rent_value,
    simple_features,
    total_reserves,
)


def make_game(n=3, active=0, seed=1):
    game = Game([Player(i, chr(65 + i)) for i in range(n)], seed=seed)
    game.active = active
    return game


class FeatureSchemaTests(unittest.TestCase):
    def test_schema_has_23_features_and_8_simple(self):
        self.assertEqual(FEATURE_COUNT, 23)
        self.assertEqual(len(FEATURE_NAMES), 23)
        self.assertEqual(len(set(FEATURE_NAMES)), 23)
        self.assertEqual(FEATURE_NAMES[:8], SIMPLE_FEATURE_NAMES)
        self.assertEqual(len(SIMPLE_FEATURE_NAMES), 8)


class SimpleFeatureTests(unittest.TestCase):
    def test_mortgage_reserve_respects_group_buildings_and_mortgages(self):
        game = make_game()
        # Игрок 0: группа 0 с постройкой, отдельная улица, ж/д и коммуналка.
        game.owners[1] = game.owners[3] = 0
        game.levels[1] = 1
        game.owners[6] = 0
        game.owners[5] = 0
        game.owners[12] = 0
        # Заложенный объект в залог повторно не идёт.
        game.owners[11] = 0
        game.mortgaged[11] = True

        expected = BOARD[6].mortgage + BOARD[5].mortgage + BOARD[12].mortgage
        self.assertEqual(mortgage_reserve(game, game.players[0]), expected)
        self.assertFalse(is_mortgageable_now(game, 1))
        self.assertFalse(is_mortgageable_now(game, 3))
        self.assertTrue(is_mortgageable_now(game, 6))
        self.assertTrue(is_mortgageable_now(game, 5))
        self.assertTrue(is_mortgageable_now(game, 12))
        self.assertFalse(is_mortgageable_now(game, 11))

    def test_full_liquidation_does_not_duplicate_mortgage_reserve(self):
        game = make_game()
        game.owners[1] = game.owners[3] = 0
        game.levels[1], game.levels[3] = 2, 1
        game.owners[6] = 0
        game.owners[5] = 0
        game.owners[12] = 0

        now = mortgage_reserve(game, game.players[0])
        full = full_liquidation_reserve(game, game.players[0])
        buildings = building_sale_value(game, game.players[0])
        after_sale_mortgages = sum(
            BOARD[i].mortgage
            for i in PROPERTY_INDICES
            if game.owners[i] == 0 and not game.mortgaged[i]
        )

        self.assertEqual(
            buildings,
            game.levels[1] * (BOARD[1].build // 2)
            + game.levels[3] * (BOARD[3].build // 2),
        )
        # Признак 2 + 3 = все залоги после сноса + выручка от построек.
        self.assertEqual(now + full, after_sale_mortgages + buildings)
        # Группа 0 в признак 2 не входила, а в признак 3 входит.
        self.assertEqual(
            full,
            buildings + BOARD[1].mortgage + BOARD[3].mortgage,
        )

    def test_hotel_liquidation_counts_as_five_levels(self):
        game = make_game()
        game.owners[1] = game.owners[3] = 0
        game.levels[1] = 5
        game.levels[3] = 0
        self.assertEqual(building_sale_value(game, game.players[0]),
                         5 * (BOARD[1].build // 2))

    def test_total_reserves_equals_cash_plus_all_liquidity(self):
        game = make_game()
        player = game.players[0]
        player.cash = 137
        game.owners[1] = game.owners[3] = 0
        game.levels[1] = 3
        game.owners[5] = 0
        game.owners[11] = 0
        game.mortgaged[11] = True

        buildings = building_sale_value(game, player)
        all_mortgages = sum(
            BOARD[i].mortgage
            for i in PROPERTY_INDICES
            if game.owners[i] == 0 and not game.mortgaged[i]
        )
        self.assertEqual(total_reserves(game, player),
                         player.cash + buildings + all_mortgages)
        self.assertEqual(
            total_reserves(game, player),
            player.cash + mortgage_reserve(game, player)
            + full_liquidation_reserve(game, player),
        )

    def test_counts_redeem_cost_jail_and_turn_order(self):
        game = make_game(n=3, active=1)
        player = game.players[0]
        player.cash = 321
        player.jail = 2
        game.players[2].out = True  # порядок считается среди всех мест

        game.owners[1] = 0
        game.owners[3] = 0
        game.mortgaged[3] = True
        game.owners[5] = 0
        game.owners[12] = 0
        game.mortgaged[12] = True

        expected_redeem = (BOARD[3].mortgage + BOARD[3].interest
                           + BOARD[12].mortgage + BOARD[12].interest)
        self.assertEqual(mortgage_redeem_cost(game, player), expected_redeem)
        self.assertEqual(
            simple_features(game, player),
            (321, BOARD[1].mortgage + BOARD[5].mortgage,
             building_sale_value(game, player), 2, 2,
             expected_redeem, 2, 2),
        )

        player.jail = 0
        self.assertEqual(simple_features(game, player)[6], 0)
        self.assertEqual(simple_features(game, game.players[1])[7], 0)
        self.assertEqual(simple_features(game, game.players[2])[7], 1)

    def test_no_properties(self):
        game = make_game(n=2, active=0)
        player = game.players[1]
        player.cash = 42
        self.assertEqual(simple_features(game, player),
                         (42, 0, 0, 0, 0, 0, 0, 1))


class RentHelperTests(unittest.TestCase):
    def test_rent_for_lot_station_and_utility(self):
        game = make_game()
        owners = list(game.owners)
        levels = list(game.levels)
        mortgaged = list(game.mortgaged)

        # Обычная улица без монополии.
        owners[1] = 1
        self.assertEqual(rent_value(1, owners, levels, mortgaged), BOARD[1].base)
        # Монополия без домов удваивает базовую аренду.
        owners[3] = 1
        self.assertEqual(rent_value(1, owners, levels, mortgaged), 2 * BOARD[1].base)
        # Дом использует таблицу ренты.
        levels[1] = 1
        self.assertEqual(rent_value(1, owners, levels, mortgaged), BOARD[1].rents[1])
        # Залог обнуляет аренду.
        mortgaged[1] = True
        self.assertEqual(rent_value(1, owners, levels, mortgaged), 0)

        # Ж/д: 25/50/100/200 по числу станций.
        owners[5] = 1
        self.assertEqual(rent_value(5, owners, levels, mortgaged), 25)
        owners[15] = 1
        self.assertEqual(rent_value(5, owners, levels, mortgaged), 50)
        # Коммунальные: 4x или 10x от заданной суммы кубиков.
        owners[12] = 1
        self.assertEqual(rent_value(12, owners, levels, mortgaged, dice_sum=11), 44)
        owners[28] = 1
        self.assertEqual(rent_value(12, owners, levels, mortgaged, dice_sum=11), 110)

    def test_current_rent_matches_engine_rule(self):
        game = make_game()
        game.owners[1] = game.owners[3] = 0
        game.levels[1] = 2
        game.dice = [3, 4]
        self.assertEqual(current_rent(game, 1), game.rent(1))

    def test_group_complete(self):
        owners = [-1] * len(BOARD)
        owners[1] = owners[3] = 0
        self.assertTrue(group_complete(owners, 0, 0))
        owners[3] = 1
        self.assertFalse(group_complete(owners, 0, 0))
        self.assertFalse(group_complete(owners, -1, 0))
        self.assertFalse(group_complete(owners, 0, -1))


if __name__ == "__main__":
    unittest.main()
