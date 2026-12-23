import unittest

from engine import BOARD
from engine import Game, Player
from ml.features import (
    absolute_developed_field,
    current_field,
    developed_field,
    field_delta_values,
    field_features,
    field_metrics,
)


def make_game(n=2, seed=1):
    return Game([Player(i, chr(65 + i)) for i in range(n)], seed=seed)


def almost(test, actual, expected):
    test.assertAlmostEqual(actual, expected, places=9)


class FieldStateTests(unittest.TestCase):
    def test_current_field_is_a_copy(self):
        game = make_game()
        game.owners[1] = 0
        game.levels[1] = 2
        game.mortgaged[3] = True
        field = current_field(game)
        self.assertEqual(field.owners, tuple(game.owners))
        self.assertEqual(field.levels, tuple(game.levels))
        self.assertEqual(field.mortgaged, tuple(game.mortgaged))
        game.owners[1] = 1
        self.assertEqual(field.owners[1], 0)

    def test_developed_field_only_full_groups(self):
        game = make_game()
        game.owners[1] = game.owners[3] = 0
        game.levels[1], game.levels[3] = 2, 1
        game.mortgaged[3] = True
        # Неполная группа и ж/д не должны меняться.
        game.owners[6] = 1
        game.mortgaged[6] = True
        game.owners[5] = 0
        game.mortgaged[5] = True

        field = developed_field(game)
        self.assertEqual(field.owners, tuple(game.owners))
        self.assertEqual([field.levels[i] for i in (1, 3)], [5, 5])
        self.assertFalse(field.mortgaged[1])
        self.assertFalse(field.mortgaged[3])
        self.assertEqual(field.levels[6], 0)
        self.assertTrue(field.mortgaged[6])
        self.assertTrue(field.mortgaged[5])
        # Исходная партия не изменилась.
        self.assertEqual(game.levels[1], 2)
        self.assertTrue(game.mortgaged[3])

    def test_absolute_field_transfers_single_free_street(self):
        game = make_game()
        game.owners[6] = game.owners[8] = 0
        game.mortgaged[6] = True

        developed = developed_field(game)
        self.assertEqual(developed.owners[9], -1)
        self.assertEqual([developed.levels[i] for i in (6, 8, 9)], [0, 0, 0])
        self.assertTrue(developed.mortgaged[6])

        absolute = absolute_developed_field(game)
        self.assertEqual(absolute.owners[9], 0)
        self.assertEqual([absolute.levels[i] for i in (6, 8, 9)], [5, 5, 5])
        self.assertFalse(any(absolute.mortgaged[i] for i in (6, 8, 9)))

    def test_absolute_field_does_not_transfer_multiple_free_streets(self):
        game = make_game()
        game.owners[6] = 0
        absolute = absolute_developed_field(game)
        self.assertEqual(absolute.owners[8], -1)
        self.assertEqual(absolute.owners[9], -1)
        self.assertEqual(absolute.levels[6], 0)

    def test_absolute_field_does_not_transfer_when_owners_differ(self):
        game = make_game()
        game.owners[6] = 0
        game.owners[8] = 1
        absolute = absolute_developed_field(game)
        self.assertEqual(absolute.owners[9], -1)
        self.assertEqual(absolute.levels[6], 0)
        self.assertEqual(absolute.levels[8], 0)


class FieldMetricTests(unittest.TestCase):
    def test_empty_board_only_taxes(self):
        game = make_game()
        expected, second_worst = field_metrics(game, game.players[0])
        almost(self, expected, -7.5)
        almost(self, second_worst, -100.0)

        features = field_features(game, game.players[0])
        almost(self, features[0], -7.5)
        almost(self, features[1], -100.0)
        for value in features[2:]:
            almost(self, value, 0.0)

    def test_simple_ownership_income_and_expenses(self):
        game = make_game()
        game.owners[1] = 0
        game.owners[3] = 1
        player = game.players[0]

        # Income = 1/40 * base rent улицы 1.
        income = BOARD[1].base / 40
        expected = income - (BOARD[3].base + 200 + 100) / 40
        second_worst = income - 100
        actual_expected, actual_second = field_metrics(game, player)
        almost(self, actual_expected, expected)
        almost(self, actual_second, second_worst)

        deltas = field_delta_values(game, player)
        self.assertEqual(len(deltas), 40)
        self.assertEqual(sorted(deltas)[1], actual_second)
        # Значения от разных клеток не схлопываются: на пустом поле
        # второй худший результат — налог 100, а не один из нулей.
        self.assertNotEqual(actual_second, 0.0)

    def test_complete_group_is_developed_to_hotels(self):
        game = make_game()
        game.owners[1] = game.owners[3] = 0
        game.levels[1] = game.levels[3] = 1
        player = game.players[0]

        current_income = (BOARD[1].rents[1] + BOARD[3].rents[1]) / 40
        developed_income = (BOARD[1].rents[5] + BOARD[3].rents[5]) / 40
        current_expected = current_income - 7.5
        current_second = current_income - 100
        developed_expected = developed_income - 7.5
        developed_second = developed_income - 100

        features = field_features(game, player)
        almost(self, features[0], current_expected)
        almost(self, features[1], current_second)
        almost(self, features[2], developed_expected - current_expected)
        almost(self, features[3], developed_second - current_second)
        # Группа уже полная, поэтому абсолютное поле совпадает с развитым.
        almost(self, features[4], 0.0)
        almost(self, features[5], 0.0)

    def test_absolute_development_transfers_free_street(self):
        game = make_game()
        game.owners[6] = game.owners[8] = 0
        player = game.players[0]

        current_income = (BOARD[6].base + BOARD[8].base) / 40
        absolute_income = sum(BOARD[i].rents[5] for i in (6, 8, 9)) / 40
        current_expected = current_income - 7.5
        current_second = current_income - 100
        absolute_expected = absolute_income - 7.5
        absolute_second = absolute_income - 100

        features = field_features(game, player)
        almost(self, features[0], current_expected)
        almost(self, features[1], current_second)
        # Развитое поле не передаёт свободную улицу.
        almost(self, features[2], 0.0)
        almost(self, features[3], 0.0)
        almost(self, features[4], absolute_expected - current_expected)
        almost(self, features[5], absolute_second - current_second)

    def test_absolute_development_without_transfer_is_noop(self):
        game = make_game()
        game.owners[6] = 0
        player = game.players[0]
        features = field_features(game, player)
        for value in features[2:]:
            almost(self, value, 0.0)

    def test_utilities_use_dice_sum_seven(self):
        game = make_game()
        game.owners[12] = game.owners[28] = 1
        game.dice = [1, 1]  # текущий бросок не должен влиять на признак
        player = game.players[0]

        expected, second_worst = field_metrics(game, player)
        almost(self, expected, -(70 + 70 + 200 + 100) / 40)
        almost(self, second_worst, -100.0)

        owner_expected, owner_second = field_metrics(game, game.players[1])
        almost(self, owner_expected, 140 / 40 - 7.5)
        almost(self, owner_second, 140 / 40 - 100)

    def test_income_uses_active_player_count(self):
        game = make_game(n=3)
        game.players[2].out = True
        game.owners[1] = 0
        player = game.players[0]

        # На клетке 0 нет расхода, поэтому Delta(0) равен Income.
        self.assertAlmostEqual(field_delta_values(game, player)[0],
                               BOARD[1].base / 40, places=9)


if __name__ == "__main__":
    unittest.main()
