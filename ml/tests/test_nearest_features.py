import math
import unittest

from engine import BOARD
from engine import Game, Player
from ml.features import (
    FEATURE_COUNT,
    FEATURE_NAMES,
    PROPERTY_INDICES,
    feature_vector,
    field_features,
    following_tiles,
    free_property_price,
    mandatory_landing_cost,
    nearest_features,
    simple_features,
)
from ml.forecast import forecast_features


def make_game(n=2, seed=1):
    return Game([Player(i, chr(65 + i)) for i in range(n)], seed=seed)


class GeometryAndComponentsTests(unittest.TestCase):
    def test_following_tiles_starts_after_current_and_wraps(self):
        self.assertEqual(following_tiles(0, 3), (1, 2, 3))
        self.assertEqual(following_tiles(38, 8),
                         (39, 0, 1, 2, 3, 4, 5, 6))
        self.assertEqual(following_tiles(39, 2), (0, 1))

    def test_free_property_price_only_for_bank_property(self):
        game = make_game()
        # По умолчанию все объекты свободны.
        self.assertEqual(free_property_price(game, 1), 60)
        self.assertEqual(free_property_price(game, 5), 200)
        self.assertEqual(free_property_price(game, 12), 150)
        # Не недвижимость.
        self.assertEqual(free_property_price(game, 0), 0)
        self.assertEqual(free_property_price(game, 2), 0)
        self.assertEqual(free_property_price(game, 4), 0)
        # Занятая недвижимость не свободна.
        game.owners[1] = 1
        self.assertEqual(free_property_price(game, 1), 0)

    def test_mandatory_landing_cost_taxes_free_and_own(self):
        game = make_game()
        player = game.players[0]
        for index in range(len(BOARD)):
            expected = BOARD[index].price if BOARD[index].kind == "tax" else 0
            self.assertEqual(mandatory_landing_cost(game, player, index),
                             expected, msg=f"tile {index}")

        # Своя недвижимость и заложенная чужая не создают расходов.
        game.owners[1] = 0
        game.owners[3] = 1
        game.mortgaged[3] = True
        game.owners[6] = 1
        self.assertEqual(mandatory_landing_cost(game, player, 1), 0)
        self.assertEqual(mandatory_landing_cost(game, player, 3), 0)
        self.assertGreater(mandatory_landing_cost(game, player, 6), 0)

    def test_mandatory_landing_cost_lots_and_monopoly(self):
        game = make_game()
        player = game.players[0]

        # Одиночная улица без полной группы: базовая рента.
        game.owners[1] = 1
        self.assertEqual(mandatory_landing_cost(game, player, 1),
                         BOARD[1].base)

        # Полная группа без построек: удвоенная базовая рента.
        game.owners[3] = 1
        self.assertEqual(mandatory_landing_cost(game, player, 1),
                         2 * BOARD[1].base)
        self.assertEqual(mandatory_landing_cost(game, player, 3),
                         2 * BOARD[3].base)

        # Постройки на конкретной улице используют её таблицу рент.
        game.levels[3] = 2
        self.assertEqual(mandatory_landing_cost(game, player, 3),
                         BOARD[3].rents[2])

    def test_mandatory_landing_cost_stations(self):
        game = make_game()
        player = game.players[0]
        game.owners[5] = 1
        self.assertEqual(mandatory_landing_cost(game, player, 5), 25)
        game.owners[15] = 1
        self.assertEqual(mandatory_landing_cost(game, player, 5), 50)
        game.owners[5] = 0
        # У игрока теперь одна станция, у соперника — только станция 15.
        self.assertEqual(mandatory_landing_cost(game, player, 15), 25)

    def test_mandatory_landing_cost_utilities_use_dice_sum_eleven(self):
        game = make_game()
        player = game.players[0]
        game.dice = [1, 1]  # текущий бросок не должен влиять
        game.owners[12] = 1
        self.assertEqual(mandatory_landing_cost(game, player, 12), 44)
        game.owners[28] = 1
        self.assertEqual(mandatory_landing_cost(game, player, 12), 110)

    def test_chance_and_chest_are_zero_even_with_expensive_cards(self):
        game = make_game()
        player = game.players[0]
        for index in (2, 7, 17, 22, 33, 36):
            self.assertEqual(BOARD[index].kind in ("chance", "chest"), True)
            self.assertEqual(mandatory_landing_cost(game, player, index), 0)


class NearestFeatureTests(unittest.TestCase):
    def test_empty_board_windows_and_duplicate_second_values(self):
        game = make_game()
        player = game.players[0]

        # В 8 клетках максимум свободной цены — станция 5 (200),
        # максимум расходов — налог 200 на клетке 4.
        # В 16 клетках вторая цена — тоже 200 (дубли станций 5 и 15),
        # а положительный расход только один, поэтому второй расход 0.
        # В 24 клетках вторая цена — 220 (дубли улиц 21 и 23).
        self.assertEqual(nearest_features(game, player),
                         (200, 200, 200, 0, 220, 0))

    def test_owned_properties_leave_free_list_and_add_rent_costs(self):
        game = make_game()
        player = game.players[0]
        # player 1 владеет полной группой 0 (клетки 1 и 3) и улицей 6.
        game.owners[1] = game.owners[3] = 1
        game.owners[6] = 1

        # Окно 8: свободные максимумы 200 (станция 5), расход 200 (налог).
        # Окно 16: вторая свободная цена 200 (станции 5 и 15),
        # второй расход 8 — рента полной группы без построек на клетке 3.
        # Окно 24: вторая свободная цена 220 (улицы 21 и 23),
        # второй расход по-прежнему 8.
        self.assertEqual(nearest_features(game, player),
                         (200, 200, 200, 8, 220, 8))

    def test_second_free_price_is_zero_when_not_enough_free_objects(self):
        game = make_game()
        player = game.players[0]
        # Все объекты, кроме улицы 1, принадлежат игроку 0.
        for index in PROPERTY_INDICES:
            if index != 1:
                game.owners[index] = 0

        # В каждом окне ровно один свободный объект ценой 60.
        # Положительный расход только налог 200 на клетке 4.
        self.assertEqual(nearest_features(game, player),
                         (60, 200, 0, 0, 0, 0))

    def test_equal_costs_from_different_tiles_are_counted_separately(self):
        game = make_game()
        player = game.players[0]
        # Все четыре станции у соперника: каждая приносит ренту 200.
        for index in (5, 15, 25, 35):
            game.owners[index] = 1

        # В окне 8 расходы: налог 200 и станция 5 (200) -> максимум 200.
        # В окне 16 расходы: налог, станции 5 и 15 — три значения по 200,
        # поэтому второй расход равен 200, а не схлопывается в 0.
        # Свободные цены: 100; вторая среди 16 — 160; вторая среди 24 — 220.
        self.assertEqual(nearest_features(game, player),
                         (100, 200, 160, 200, 220, 200))

    def test_second_costs_are_zero_with_only_one_positive_cost(self):
        game = make_game()
        player = game.players[0]
        # Оставляем в окнах только один положительный расход — налог 200,
        # все объекты свободны; бесплатных расходов у попаданий на них нет.
        self.assertEqual(nearest_features(game, player)[3], 0)
        self.assertEqual(nearest_features(game, player)[5], 0)

    def test_nearest_features_do_not_mutate_game(self):
        game = make_game()
        player = game.players[0]
        game.owners[1] = 1
        game.levels[1] = 3
        game.mortgaged[3] = True
        owners = list(game.owners)
        levels = list(game.levels)
        mortgaged = list(game.mortgaged)

        nearest_features(game, player)
        self.assertEqual(game.owners, owners)
        self.assertEqual(game.levels, levels)
        self.assertEqual(game.mortgaged, mortgaged)


class FeatureVectorTests(unittest.TestCase):
    def test_vector_has_23_features_in_schema_order(self):
        game = make_game(n=2)
        game.owners[1] = 1
        game.owners[3] = game.owners[6] = 0
        game.levels[3] = 2
        player = game.players[0]

        expected = (
            simple_features(game, player)
            + field_features(game, player)
            + forecast_features(game, player)
            + nearest_features(game, player)
        )
        vector = feature_vector(game, player)
        self.assertEqual(len(FEATURE_NAMES), FEATURE_COUNT)
        self.assertEqual(len(vector), FEATURE_COUNT)
        self.assertEqual(vector, expected)
        self.assertTrue(all(math.isfinite(value) for value in vector))

    def test_vector_for_active_players_with_two_three_four_players(self):
        for n in (2, 3, 4):
            with self.subTest(players=n):
                game = make_game(n=n)
                # Выбывший игрок не должен попадать в набор активных,
                # но вектор для оставшегося активного игрока считается.
                if n > 2:
                    game.players[-1].out = True
                player = game.players[0]
                vector = feature_vector(game, player)
                self.assertEqual(len(vector), FEATURE_COUNT)
                self.assertTrue(all(math.isfinite(value) for value in vector))


if __name__ == "__main__":
    unittest.main()
