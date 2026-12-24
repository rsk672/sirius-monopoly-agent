import unittest

from engine import Game, Player, STATIONS
from bots.llm.economy import network
from bots.llm.state import menu, resolve, snapshot


class RuleTests(unittest.TestCase):
    def test_income_matches_actual_rent_for_every_station_layout(self):
        # Лот может быть свободен, действовать или быть в залоге.
        from itertools import product
        g = Game([Player(0, "A"), Player(1, "B")])
        for flags in product(range(3), repeat=len(STATIONS)):
            for flag, j in zip(flags, STATIONS):
                g.owners[j] = 0 if flag else -1
                g.mortgaged[j] = flag == 2
            data = network(snapshot(g), 0)
            self.assertEqual(data["one_each"], sum(g.rent(j) for j in STATIONS))
            self.assertEqual(data["active"], flags.count(1))

    def test_sale_checks_buyers_budget(self):
        game = Game([Player(0, "A"), Player(1, "B")])
        game.owners[5] = 0
        game.players[1].cash = 60
        options = menu(game)
        for price in (-1, 0, True, 61):
            with self.assertRaises(ValueError):
                resolve(dict(action="sell", lot=5, price=price, buyer=1), options)
        order = resolve(dict(action="sell", lot=5, price=60, buyer=1), options)
        self.assertTrue(game.apply(order))

    def test_rejected_offer_must_improve(self):
        game = Game([Player(0, "A"), Player(1, "B")])
        game.owners[5] = 1
        self.assertTrue(game.apply(dict(type="offer", lot=5, price=100)))
        self.assertTrue(game.apply(dict(type="reject")))
        options = menu(game)
        with self.assertRaises(ValueError):
            resolve(dict(action="offer", lot=5, price=100), options)
        self.assertTrue(game.apply(resolve(dict(action="offer", lot=5, price=101), options)))
