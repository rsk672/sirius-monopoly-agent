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

    def test_receipt_for_price_far_above_nominal(self):
        from bots.llm.portfolio import receipts

        g = Game([Player(0, "A"), Player(1, "B")])
        g.players[0].cash = 1750
        g.owners[16] = 1
        self.assertTrue(g.apply(dict(type="offer", lot=16, price=200)))
        self.assertTrue(g.apply(dict(type="counter", price=1495)))
        view = receipts(snapshot(g), menu(g), g.trade_history)
        for text in ("831%", "останется 255", "-1315", "1/3", "Строить здесь пока нельзя"):
            self.assertIn(text, view)
        self.assertEqual(set(g.actions()), {"accept", "reject"})

    def test_mortgaged_sale_forecast_matches_engine(self):
        from bots.llm.economy import trade_balance

        g = Game([Player(0, "A"), Player(1, "B")])
        g.owners[5] = 1
        g.mortgaged[5] = True
        self.assertTrue(g.apply(dict(type="offer", lot=5, price=130)))
        before = snapshot(g)
        forecast = trade_balance(before, 5, 130, 0, 1)
        self.assertTrue(g.apply(dict(type="accept")))
        self.assertTrue(g.apply(dict(type="keep_mortgage")))
        for role, player in zip(("buyer", "seller"), g.players):
            self.assertEqual(forecast[role + "_cash"], player.cash)
            delta = g.worth(player) - before["players"][player.id]["capital"]
            self.assertEqual(forecast[role + "_capital_delta"], delta)

    def test_building_budget_matches_redemption_and_first_house(self):
        from bots.llm.portfolio import development

        g = Game([Player(0, "A"), Player(1, "B")])
        g.players[0].cash = 853
        g.owners[1] = g.owners[3] = g.owners[5] = 0
        g.mortgaged[3] = True
        view = development(snapshot(g), menu(g))
        self.assertIn("{3: 33}", view)
        self.assertIn("ещё 100.", view)  # Только станция, без залога самой улицы.
        self.assertTrue(g.apply(dict(type="redeem", lot=3)))
        self.assertTrue(g.apply(dict(type="build", lot=1)))
        self.assertIn(f"останется {g.players[0].cash}.", view)
        self.assertIn("построить 5 за 250", development(snapshot(g), menu(g)))

    def test_building_budget_does_not_count_other_players_or_finished_groups(self):
        from bots.llm.portfolio import development

        g = Game([Player(0, "A"), Player(1, "B")])
        g.owners[1], g.owners[3] = 0, 1
        self.assertFalse(development(snapshot(g), menu(g)))
        g.owners[3] = 0
        g.levels[1] = g.levels[3] = 3
        self.assertFalse(development(snapshot(g), menu(g)))

    def test_purchase_preview_tracks_current_owners(self):
        from bots.llm.portfolio import purchase_outcomes

        g = Game([Player(0, "A"), Player(1, "B")])
        g.owners[6], g.owners[9] = 1, 0
        self.assertIn("6(100)→8", purchase_outcomes(snapshot(g), [6]))
        g.owners[8] = 0
        self.assertIn("6(100)→комплект", purchase_outcomes(snapshot(g), [6]))
