"""Проверки переговоров агента на публичной истории движка. Сеть не нужна."""

import unittest

from bots.llm.prompts import result_guidance
from bots.llm.state import menu, public_actions, resolve, snapshot
from bots.llm.tools import run, schemas
from engine import BOARD, Game, Player


def table(count=2):
    return Game([Player(i, str(i)) for i in range(count)], record=False)


def next_round(g):
    # В этих тестах кубики не нужны. Передаём ход по кругу через движок.
    for _ in g.players:
        g._advance()


def trade_schema(g):
    return next(t["function"]["parameters"] for t in schemas(snapshot(g), menu(g))
                if t["function"]["name"] == "evaluate_trade")


class Negotiations(unittest.TestCase):
    def test_prices_reset_between_turns_as_in_engine(self):
        g = table()
        g.owners[11] = 1
        self.assertTrue(g.apply(dict(type="offer", lot=11, price=140)))
        self.assertTrue(g.apply(dict(type="reject")))
        for _ in range(3):
            next_round(g)
            self.assertEqual(g.sent_trades, {})
            self.assertFalse(g.trade_blocked(1, 11, 140))
            opts = menu(g)
            self.assertNotIn("previous_offer_by_lot", public_actions(opts, snapshot(g))["offer"])
            for price in (100, 140, 150):
                self.assertEqual(resolve(dict(action="offer", lot=11, price=price), opts)["price"], price)
                trade = run("evaluate_trade", dict(lot=11, price=price), snapshot(g), opts, g.trade_history)
                self.assertEqual(trade["recent_prices"], [140])
        next_round(g)
        self.assertEqual(menu(g)["offer"]["price_by_lot"][11][0], 1)

    def test_sale_is_per_buyer_and_per_lot(self):
        g = table(3)
        g.owners[1] = g.owners[3] = 0
        self.assertTrue(g.apply(dict(type="sell", lot=1, buyer=1, price=80)))
        self.assertTrue(g.apply(dict(type="reject")))
        opts = menu(g)
        limits = opts["sell"]["max_price_by_lot_then_buyer"]
        self.assertEqual(limits[1][1], 79)
        self.assertEqual(limits[1][2], g.players[2].cash)
        self.assertEqual(limits[3][1], g.players[1].cash)
        with self.assertRaises(ValueError):
            resolve(dict(action="sell", lot=1, buyer=1, price=80), opts)
        self.assertEqual(resolve(dict(action="sell", lot=1, buyer=2, price=80), opts)["buyer"], 2)

    def test_completion_is_information_not_a_price_floor(self):
        g = table(3)
        g.owners[1], g.owners[3] = 1, 0
        opts, s = menu(g), snapshot(g)
        actions = public_actions(opts, s)
        self.assertNotIn("street_lot_buyer_min", actions["sell"])
        self.assertEqual(actions["offer"]["completes_my_street"], [1])
        for buyer in (1, 2):
            fact = run("evaluate_trade", dict(lot=3, player=buyer, price=55), s, opts, [])
            self.assertEqual(fact["buyer_completes_set"], buyer == 1)
            self.assertEqual(fact["buyer_can_build_in_group"], buyer == 1)
            self.assertEqual(fact["rent_if_three_houses_each"] is not None, buyer == 1)
            self.assertEqual(resolve(dict(action="sell", lot=3, buyer=buyer, price=55), opts)["price"], 55)
        self.assertTrue(g.apply(dict(type="sell", lot=3, buyer=1, price=55)))

    def test_mortgages_reduce_book_value(self):
        g = table()
        g.owners[1], g.owners[3] = 1, 0
        g.mortgaged[3] = True
        g.owners[12], g.owners[28] = 1, 0
        for lot, value in [(3, BOARD[3].price - BOARD[3].mortgage - BOARD[3].interest),
                             (28, BOARD[28].price)]:
            info = run("evaluate_trade", dict(lot=lot, price=100), snapshot(g), menu(g), [])
            self.assertTrue(info["buyer_completes_set"])
            self.assertEqual(info["seller_capital_delta"], 100 - value)

    def test_counter_remembers_each_sides_own_quote(self):
        g = table()
        g.owners[3] = 1
        self.assertTrue(g.apply(dict(type="offer", lot=3, price=60)))
        self.assertTrue(g.apply(dict(type="counter", price=100)))
        self.assertTrue(g.apply(dict(type="reject")))
        g._advance()
        self.assertEqual(menu(g)["sell"]["max_price_by_lot_then_buyer"][3][0], g.players[0].cash)
        g._advance()
        self.assertEqual(menu(g)["offer"]["price_by_lot"][3][0], 1)
        self.assertEqual(g.trade_replies[0]["counter"], 100)

    def test_transfer_resets_old_negotiation_even_if_lot_returns(self):
        g = table()
        g.owners[11] = 1
        for price, answer in ((140, "reject"), (145, "accept")):
            self.assertTrue(g.apply(dict(type="offer", lot=11, price=price)))
            self.assertTrue(g.apply(dict(type=answer)))
            next_round(g)
        self.assertTrue(g.apply(dict(type="sell", lot=11, buyer=1, price=160)))
        self.assertTrue(g.apply(dict(type="accept")))
        next_round(g)
        self.assertEqual(menu(g)["offer"]["price_by_lot"][11][0], 1)

    def test_partner_is_inferred_only_when_unambiguous(self):
        g = table()
        g.owners[3], g.owners[11] = 0, 1
        params = trade_schema(g)
        self.assertEqual(params["properties"]["lot"]["enum"], [3, 11])
        self.assertNotIn("player", params["properties"])
        for lot, buyer in ((3, 1), (11, 0)):
            result = run("evaluate_trade", dict(lot=lot, price=70), snapshot(g), menu(g), [])
            self.assertEqual(result["buyer"], buyer)
        with self.assertRaises(ValueError):
            run("evaluate_trade", dict(lot=11, price=70, player=0), snapshot(g), menu(g), [])

        g = table(3)
        g.owners[3], g.owners[11], g.owners[1] = 0, 2, 1
        self.assertEqual(trade_schema(g)["properties"]["player"]["enum"], [1, 2])
        before, options = snapshot(g), menu(g)
        view = public_actions(options, before)
        self.assertEqual(view["sell"]["completes_street_for_buyer_by_lot"], {3: 1})
        result = run("evaluate_trade", dict(lot=3, price=60), before, options, [])
        self.assertNotIn("buyer", result)
        self.assertEqual(set(result["by_buyer"]), {1, 2})
        self.assertEqual(result["seller_capital_delta"], 0)
        self.assertTrue(result["by_buyer"][1]["buyer_can_build_in_group"])
        self.assertIn("possible_build", result["by_buyer"][1])
        self.assertFalse(result["by_buyer"][2]["buyer_completes_set"])
        hint = result_guidance("roll", [dict(tool="evaluate_trade", result=result)])
        self.assertIn("by_buyer", hint)
        self.assertNotIn("rent_change", hint)
        self.assertEqual(before, snapshot(g))
        with self.assertRaises(ValueError):
            resolve(dict(action="sell", lot=3, price=60), options)
        for buyer in (1, 2):
            sale = resolve(dict(action="sell", lot=3, price=60, buyer=buyer), options)
            self.assertEqual(sale["buyer"], buyer)
        result = run("evaluate_trade", dict(lot=3, price=60, player=2), snapshot(g), menu(g), [])
        self.assertEqual(result["buyer"], 2)
        result = run("evaluate_trade", dict(lot=11, price=140), snapshot(g), menu(g), [])
        self.assertEqual(result["seller"], 2)

    def test_compare_sales_respects_each_limit(self):
        g = table(3)
        g.owners[3] = 0
        g.players[1].cash = 59
        s, options = snapshot(g), menu(g)
        result = run("evaluate_trade", dict(lot=3, price=60), s, options, [])
        self.assertEqual(set(result["by_buyer"]), {2})
        self.assertNotIn("buyer", result)
        for args in (dict(price=0), dict(price=100000), dict(price=60, player=1),
                     dict(price=60, next_lot=1, next_price=60)):
            with self.assertRaises(ValueError):
                run("evaluate_trade", dict(lot=3, **args), s, options, [])

    def test_prices_in_schemas_follow_the_phase(self):
        g = table()
        g.phase = "buy"
        g.actor.pos = 11
        purchase = schemas(snapshot(g), menu(g))[0]["function"]["parameters"]
        self.assertEqual(purchase["properties"]["price"]["enum"], [BOARD[11].price])
        self.assertTrue(g.apply({"type": "auction"}))
        self.assertTrue(g.apply({"type": "bid", "amount": 20}))
        auction = schemas(snapshot(g), menu(g))[0]["function"]["parameters"]
        self.assertEqual(auction["properties"]["price"]["minimum"], 21)
        g = table()
        g.owners[11] = 1
        self.assertTrue(g.apply(dict(type="offer", lot=11, price=140)))
        self.assertEqual(trade_schema(g)["properties"]["price"]["minimum"], 140)
        self.assertTrue(g.apply(dict(type="reject")))
        self.assertEqual(trade_schema(g)["properties"]["price"]["minimum"], 141)
        g.owners[13] = 1
        price = trade_schema(g)["properties"]["price"]
        self.assertIn("№11 — 140", price["description"])
        self.assertNotIn("№13", price["description"])
        self.assertEqual(price["minimum"], 1)
