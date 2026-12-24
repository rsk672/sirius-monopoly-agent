"""Проверка политики без сетевых вызовов и обучения."""

import unittest
from collections import Counter
from copy import deepcopy

from bots.arena.bench import play, seats
from bots.arena.bot import ArenaBot
from bots.arena.branches import compare
from bots.arena.value import NAMES, encode, features
from bots.bots import BotConfig, bot_step
from engine import STATIONS, Game
from play import new_session
from tournament import play_game


def new_game():
    return Game(
        [
            BotConfig(f"P{i}", code, {}).create(i, 111)
            for i, code in enumerate(("arena", "hunter", "math", "experienced"))
        ],
        111,
        record=False,
    )


class TestArena(unittest.TestCase):
    def test_registered_web_and_private_memory(self):
        session = new_session(
            {"seed": 42, "bots": ["arena", "arena"], "bot_params": {"reserve": 100}}
        )
        a, b = [p.strategy for p in session.game.players[1:]]
        self.assertIsInstance(a, ArenaBot)
        a.rejected["first"] = 100
        self.assertEqual(b.rejected, {})
        with self.assertRaises(ValueError):
            ArenaBot(model_path="../whatever.json")

    def test_public_features_and_capital(self):
        g = new_game()
        g.owners[STATIONS[0]] = 0
        g.mortgaged[STATIONS[0]] = True
        g.owners[1] = 0
        g.levels[1] = 2
        x = features(g.players[0].cash, encode(g.owners, g.levels, g.mortgaged, 0))
        self.assertEqual(len(x), len(NAMES))
        self.assertAlmostEqual(100 * (x[0] + x[2]), g.worth(g.players[0]))

    def test_cannot_read_future(self):
        g = new_game()
        g.phase = "buy"
        g.actor.pos = STATIONS[0]
        alternative = deepcopy(g)
        alternative.seed = 1234
        alternative.rng = None
        for p in alternative.players[1:]:
            p.name = "hidden"
            p.strategy = None
        self.assertEqual(g.actor.choose_action(g), alternative.actor.choose_action(alternative))
        g.actor.cash = 1
        self.assertEqual(g.actor.choose_action(g), {"type": "auction"})

    def test_insufficient_cash_and_valid_auction(self):
        g = new_game()
        g.phase = "buy"
        g.actor.pos = STATIONS[0]
        g.actor.cash = 1
        self.assertEqual(bot_step(g), {"type": "auction"})
        self.assertEqual(g.phase, "auction")
        while g.phase == "auction":
            bot_step(g)
        self.assertNotEqual(g.owners[STATIONS[0]], 0)

    def test_restricted_station_purchase(self):
        g = new_game()
        g.owners[STATIONS[0]] = 1
        p = g.actor
        self.assertIsNotNone(p.strategy.offer(g, p))
        self.assertIsNone(ArenaBot(station_offers=False).offer(g, p))
        self.assertEqual(ArenaBot(trade=False).prepare(g, p), {"type": "roll"})

    def test_station_price_depends_on_learned_weight(self):
        def price(use_model):
            g = new_game()
            g.actor.cash = 1000
            g.owners[STATIONS[0]] = 0
            g.owners[STATIONS[1]] = 1
            if not use_model:
                g.actor.strategy.params["station"] = 1.0
            action = g.actor.choose_action(g)
            self.assertEqual((action["type"], action["lot"]), ("offer", STATIONS[1]))
            self.assertTrue(g.apply(action))
            return action["price"]

        self.assertEqual(price(False), 200)
        self.assertEqual(price(True), 300)

    def test_every_seat_in_each_block(self):
        for pool in "ABC":
            self.assertEqual(
                Counter(seats(pool, i, "arena").index("arena") for i in range(24)),
                {j: 6 for j in range(4)},
            )

    def test_same_as_tournament(self):
        for seed in range(120, 124):
            i = seed % 4
            pool = "A"
            row = play((pool, seed, "arena", {}))
            bots = [
                BotConfig("candidate" if s == i else f"{b}_{s}", b, {})
                for s, b in enumerate(seats(pool, seed, "arena"))
            ]
            actual = play_game(bots, seed)
            self.assertEqual(
                (row["capital"], row["place"], row["rounds"], row["decisions"]),
                (
                    actual.bots[i].capital,
                    actual.bots[i].place,
                    actual.rounds,
                    actual.bots[i].action_count,
                ),
            )

    def test_branch_from_training(self):
        row = compare((2600000, "champion", False))
        self.assertEqual((row["buy"], row["auction"], row["old"]), (1.0, 1.0, "buy"))

    def test_self_play(self):
        for count in (2, 3, 4):
            configs = [BotConfig(f"P{i}", "arena", {}) for i in range(count)]
            self.assertEqual(min(p.place for p in play_game(configs, 91).bots), 1)


if __name__ == "__main__":
    unittest.main()
