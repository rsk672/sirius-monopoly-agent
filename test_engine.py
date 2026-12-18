import json
import unittest

from engine import BOARD, CHANCE_CARDS, CHEST_CARDS, Game
from play import restore, table


class RulesTest(unittest.TestCase):
    def setUp(self):
        self.game = Game([dict(name="А"), dict(name="Б")])

    def test_build(self):
        g = self.game
        g.owners[1] = g.owners[3] = 0
        self.assertEqual(g.rent(1), 4)
        for level in range(1, 5):
            self.assertTrue(g.apply(dict(type="build", lot=1)))
            self.assertFalse(g.apply(dict(type="build", lot=1)))
            self.assertTrue(g.apply(dict(type="build", lot=3)))
            self.assertEqual(g.rent(1), BOARD[1].rents[level])
        self.assertEqual(g.stock()["houses"], 24)
        self.assertTrue(g.apply(dict(type="build", lot=1)))
        self.assertEqual(g.stock(), dict(houses=28, hotels=11))
        self.assertEqual(g.rent(1), 250)

    def test_stock(self):
        g = self.game
        lots = [i for i,t in enumerate(BOARD) if t.kind == "lot"]
        for i in lots:
            g.owners[i] = 0
        for i in lots[:8]:
            g.levels[i] = 4
        self.assertNotIn(39, g.developable(g.actor))
        for i in lots[:12]:
            g.levels[i] = 5
        g.levels[37] = g.levels[39] = 4
        self.assertNotIn(39, g.developable(g.actor))

    def test_rent(self):
        g = self.game
        g.dice = [3, 5]
        g.owners[12] = 0
        self.assertEqual(g.rent(12), 32)
        g.owners[28] = 0
        self.assertEqual(g.rent(12), 80)
        for i, rent in zip((5, 15, 25, 35), (25, 50, 100, 200)):
            g.owners[i] = 0
            self.assertEqual(g.rent(5), rent)

    def test_jail(self):
        g = self.game
        g.doubles = 2
        g = restore(json.loads(json.dumps(table(g))))
        g.random = lambda stream: 0
        g.apply(dict(type="roll"))
        self.assertEqual((g.active, g.players[0].jail, g.players[0].pos), (1, 3, 10))

    def test_events(self):
        for pool in (CHANCE_CARDS, CHEST_CARDS):
            self.assertEqual(sum(c.get("weight", 1) for c in pool), 16)
        g = self.game
        p = g.actor
        p.pos = 36
        g.last_move = {}
        g.random = lambda stream: 0
        g._draw_card(p, [dict(title="Назад", back=True)], "Шанс")
        self.assertEqual((p.pos, p.cash), (0, 1700))
        self.assertEqual(g.last_card["kind"], "Общественная казна")

    def test_custom_bid(self):
        g = self.game
        g.phase = "buy"
        g.actor.pos = 1
        self.assertTrue(g.apply(dict(type="auction")))
        self.assertTrue(g.apply(dict(type="bid", amount=37)))
        for amount in (37, 36, 38.5, 1501):
            self.assertFalse(g.apply(dict(type="bid", amount=amount)))
        self.assertTrue(g.apply(dict(type="bid", amount=38)))
        self.assertTrue(g.apply(dict(type="pass")))
        self.assertEqual((g.owners[1], g.players[0].cash), (0, 1462))

    def test_sale_and_purchase(self):
        g = self.game
        g.players[0].kind = "human"
        g.owners[1] = 0
        self.assertFalse(g.apply(dict(type="sell", lot=1, buyer=0, price=53)))
        self.assertTrue(g.apply(dict(type="sell", lot=1, buyer=1, price=53)))
        self.assertTrue(g.apply(dict(type="accept")))
        self.assertEqual((g.owners[1], g.players[0].cash), (1, 1553))
        self.assertNotIn("offer", g.actions())
        g.traded = False
        self.assertTrue(g.apply(dict(type="offer", lot=1, price=1)))
        self.assertTrue(g.apply(dict(type="counter", price=60)))
        self.assertTrue(g.trade["countered"])
        self.assertTrue(g.apply(dict(type="accept")))
        self.assertEqual(g.owners[1], 0)
        self.assertEqual(sum(p.cash for p in g.players), 3000)
