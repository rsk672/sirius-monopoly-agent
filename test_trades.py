import json
import unittest

from bots import bot_step
from engine import BOARD, Game
from play import handle_api, restore, table


class TradeTests(unittest.TestCase):
    def setUp(self):
        self.game = Game([dict(name="Вы", kind="human"), dict(name="Простой 1"), dict(name="Простой 2")])
        self.game.owners[1] = 0
        self.game.owners[3] = 1
        self.game.owners[5] = 2

    def test_limit_counts_proposals_across_opponents(self):
        g = self.game
        self.assertFalse(g.apply(dict(type="offer", lot=3, price=-1)))
        self.assertEqual(g.trade_count, 0)
        self.assertTrue(g.apply(dict(type="offer", lot=3, price=20)))
        self.assertTrue(g.apply(dict(type="counter", price=25)))
        self.assertTrue(g.apply(dict(type="accept")))
        self.assertEqual(g.trade_count, 1)
        self.assertTrue(g.apply(dict(type="sell", lot=1, buyer=2, price=40)))
        self.assertTrue(g.apply(dict(type="reject")))
        g = restore(json.loads(json.dumps(table(g))))
        self.assertEqual(g.trade_count, 2)
        self.assertTrue(g.apply(dict(type="offer", lot=5, price=100)))
        self.assertTrue(g.apply(dict(type="reject")))
        self.assertEqual(g.trade_count, 3)
        self.assertFalse(g.apply(dict(type="offer", lot=5, price=110)))
        self.assertFalse(g.apply(dict(type="sell", lot=1, buyer=1, price=50)))
        self.assertNotIn("sell", g.actions())
        self.assertNotIn("offer", g.actions())

    def test_double_preserves_limit_next_turn_resets_it(self):
        g = self.game
        for _ in range(3):
            self.assertTrue(g.apply(dict(type="offer", lot=3, price=25)))
            self.assertTrue(g.apply(dict(type="reject")))
        rolls = iter([.2, .2, 0, .8])  # Налог (2+2), затем клетка 10 (1+5)
        g.random = lambda stream: next(rolls)
        self.assertTrue(g.apply(dict(type="roll")))
        self.assertEqual((g.active, g.trade_count), (0, 3))
        self.assertNotIn("offer", g.actions())
        self.assertTrue(g.apply(dict(type="roll")))
        self.assertEqual((g.active, g.trade_count), (1, 0))
        self.assertIn("sell", g.actions())

    def test_bot_names_by_type(self):
        for styles, names in [
            (["random", "random", "build"], ["Рандом 1", "Рандом 2", "Строитель 1"]),
            (["build", "smart", "build"], ["Строитель 1", "Умный 1", "Строитель 2"]),
            (["trading"], ["Торговец 1"]),
        ]:
            with self.subTest(styles=styles):
                state = handle_api("/api/new", dict(bots=styles, seed=42))
                game = restore(json.loads(json.dumps(state)))
                self.assertEqual([p.name for p in game.players], ["Вы", *names])

    def test_choice_per_seat_and_strategies(self):
        styles = ["simple", "build", "trading"]
        state = handle_api("/api/new", dict(bots=styles, seed=42, bot_params=dict(reserve=200)))
        g = restore(json.loads(json.dumps(state)))
        self.assertEqual([p.style for p in g.players[1:]], styles)
        self.assertTrue(all(p.bot_params["reserve"] == 200 for p in g.players[1:]))
        g.active = 2
        g.owners[1] = g.owners[3] = 2
        bot_step(g)
        self.assertEqual(sum(g.levels), 1)
        g.active = 3
        g.owners[37], g.owners[39] = 3, 0
        bot_step(g)
        self.assertEqual((g.trade["from"], g.trade["to"], g.trade["lot"]), (3, 0, 39))
        self.assertTrue(g.apply(dict(type="reject")))
        self.assertEqual(g.trade_count, 1)

    def test_smart_counter(self):
        g = self.game
        g.players[2].style = "smart"
        self.assertTrue(g.apply(dict(type="offer", lot=5, price=10)))
        bot_step(g)
        self.assertEqual((g.trade["price"], g.actor.id, g.trade_count), (BOARD[5].price, 0, 1))

    def test_invalid_roster_and_old_client(self):
        for codes in [[], ["simple"]*4, ["build", "unknown"], "trading", [None]]:
            with self.subTest(codes=codes), self.assertRaises(ValueError):
                handle_api("/api/new", dict(bots=codes, seed=42))
        state = handle_api("/api/new", dict(bot="simple", opponents=2, seed=42))
        self.assertEqual([p["style"] for p in state["players"][1:]], ["simple", "simple"])
        del state["trade_count"]
        state["traded"] = True
        self.assertEqual(restore(state).trade_count, 1)
