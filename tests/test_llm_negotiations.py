"""Проверки переговоров агента на публичной истории движка. Сеть не нужна."""

import unittest
from unittest.mock import patch

from bots.llm.llm_bot import LLMBot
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
    def test_same_price_is_blocked_for_three_rounds_only_for_agent(self):
        g = table()
        g.owners[11] = 1
        self.assertTrue(g.apply(dict(type="offer", lot=11, price=140)))
        self.assertTrue(g.apply(dict(type="reject")))
        for _ in range(3):
            next_round(g)
            self.assertEqual(g.sent_trades, {})
            self.assertFalse(g.trade_blocked(1, 11, 140))
            opts = menu(g)
            self.assertEqual(public_actions(opts, snapshot(g))["offer"]["previous_offer_by_lot"], {11: 140})
            for price in (100, 140):
                with self.assertRaises(ValueError):
                    resolve(dict(action="offer", lot=11, price=price), opts)
                with self.assertRaises(ValueError):
                    run("evaluate_trade", dict(lot=11, price=price), snapshot(g), opts, g.trade_history)
            self.assertEqual(resolve(dict(action="offer", lot=11, price=150), opts)["price"], 150)
        next_round(g)
        self.assertEqual(menu(g)["offer"]["price_by_lot"][11][0], 1)

    def test_sale_is_per_buyer_and_per_lot(self):
        g = table(3)
        g.owners[1] = g.owners[3] = 0
        self.assertTrue(g.apply(dict(type="sell", lot=1, buyer=1, price=80)))
        self.assertTrue(g.apply(dict(type="reject")))
        next_round(g)
        opts = menu(g)
        limits = opts["sell"]["max_price_by_lot_then_buyer"]
        self.assertEqual(limits[1][1], 79)
        self.assertEqual(limits[1][2], g.players[2].cash)
        self.assertEqual(limits[3][1], g.players[1].cash)
        with self.assertRaises(ValueError):
            resolve(dict(action="sell", lot=1, buyer=1, price=80), opts)
        self.assertEqual(resolve(dict(action="sell", lot=1, buyer=2, price=80), opts)["buyer"], 2)

    def test_street_premium_is_per_buyer_and_does_not_change_engine(self):
        g = table(3)
        g.owners[1], g.owners[3] = 1, 0
        opts, s = menu(g), snapshot(g)
        actions = public_actions(opts, s)
        self.assertEqual(actions["sell"]["street_lot_buyer_min"], [[3, 1, 90]])
        self.assertEqual(actions["offer"]["completes_my_street"], [1])
        with patch.dict("os.environ", LLM_LOG_DIR="off"):
            agent = LLMBot(max_requests=0)
        for buyer, price, expected in [(1, 89, "roll"), (1, 90, "sell"), (2, 60, "sell")]:
            sale = dict(type="sell", lot=3, buyer=buyer, price=price)
            with patch.object(agent.fallback_bot, "choose_action", return_value=sale):
                self.assertEqual(agent.choose_action(g)["type"], expected)
        self.assertTrue(g.apply(dict(type="sell", lot=3, buyer=1, price=60)))

    def test_only_streets_get_a_premium_and_mortgages_reduce_book_value(self):
        g = table()
        g.owners[1], g.owners[3] = 1, 0
        g.mortgaged[3] = True
        g.owners[12], g.owners[28] = 1, 0
        for lot, minimum in [(3, 90 - BOARD[3].mortgage - BOARD[3].interest),
                             (28, BOARD[28].price)]:
            info = run("evaluate_trade", dict(lot=lot, price=100), snapshot(g), menu(g), [])
            self.assertTrue(info["buyer_completes_set"])
            self.assertEqual(info["min_sale_price"], minimum)

    def test_counter_remembers_each_sides_own_quote(self):
        g = table()
        g.owners[3] = 1
        self.assertTrue(g.apply(dict(type="offer", lot=3, price=60)))
        self.assertTrue(g.apply(dict(type="counter", price=100)))
        self.assertTrue(g.apply(dict(type="reject")))
        g._advance()
        self.assertEqual(menu(g)["sell"]["max_price_by_lot_then_buyer"][3][0], 99)
        g._advance()
        self.assertEqual(menu(g)["offer"]["price_by_lot"][3][0], 61)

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

    def test_budget_fallback_cannot_resend_a_rejected_price(self):
        g = table()
        g.owners[11] = 1
        old = dict(type="offer", lot=11, price=140)
        self.assertTrue(g.apply(old))
        self.assertTrue(g.apply(dict(type="reject")))
        next_round(g)
        with patch.dict("os.environ", LLM_LOG_DIR="off"):
            agent = LLMBot(max_requests=0)
        with patch.object(agent.fallback_bot, "choose_action", return_value=old):
            self.assertEqual(agent.choose_action(g), {"type": "roll"})
            self.assertEqual(agent.last_diagnostic["blocked_fallback_trade"], old)
        g.actor.cash = 140
        self.assertNotIn("offer", menu(g))
        self.assertEqual(agent.choose_action(g), {"type": "roll"})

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
        g.owners[3], g.owners[11] = 0, 2
        self.assertEqual(trade_schema(g)["properties"]["player"]["enum"], [1, 2])
        with self.assertRaises(ValueError):
            run("evaluate_trade", dict(lot=3, price=60), snapshot(g), menu(g), [])
        result = run("evaluate_trade", dict(lot=3, price=60, player=2), snapshot(g), menu(g), [])
        self.assertEqual(result["buyer"], 2)
        result = run("evaluate_trade", dict(lot=11, price=140), snapshot(g), menu(g), [])
        self.assertEqual(result["seller"], 2)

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
        next_round(g)
        self.assertEqual(trade_schema(g)["properties"]["price"]["minimum"], 141)
        g.owners[13] = 1
        price = trade_schema(g)["properties"]["price"]
        self.assertIn("№11 — 140", price["description"])
        self.assertNotIn("№13", price["description"])
        self.assertEqual(price["minimum"], 1)
