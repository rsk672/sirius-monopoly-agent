import tomllib
import unittest
from pathlib import Path

from bots.experienced_bot import ExperiencedBot
from bots.bots import BotConfig
from bots import math_bot
from engine import BOARD, GROUPS, Game, Player


class MathBotTests(unittest.TestCase):
    def setUp(self):
        self.bot = math_bot.MathBot()
        self.player = Player(0, "Math")
        self.game = Game([self.player, Player(1, "Other")])

    def test_jail_is_different_from_visiting(self):
        # С клетки 23 сумма 7 отправляет в тюрьму, на клетке 30 остаться нельзя.
        self.player.pos = 23
        dist = self.bot._roll_distribution(self.game, self.player)
        self.assertAlmostEqual(sum(dist), 1)
        self.assertEqual(dist[30], 0)
        self.assertGreaterEqual(dist[10], 6 / 36)
        # Обычный визит на клетку 10 не лишает игрока следующего хода.
        transitions = math_bot._traffic_transitions()
        n = len(BOARD)
        self.assertAlmostEqual(transitions[3][10], 6 / 36)
        self.assertAlmostEqual(transitions[23][n], dist[10])
        self.assertEqual(transitions[23][30], 0)

    def test_traffic_starts_jail_with_three_attempts(self):
        transitions = math_bot._traffic_transitions()
        n = len(BOARD)
        for row in transitions:
            self.assertAlmostEqual(sum(row), 1)
        self.assertGreaterEqual(transitions[23][n], 6 / 36)
        self.assertEqual(transitions[23][n + 2], 0)
        self.assertAlmostEqual(transitions[n][n + 1], 30 / 36)
        self.assertAlmostEqual(transitions[n + 1][n + 2], 30 / 36)
        self.assertEqual(transitions[n + 2][n + 2], 0)

    def test_build_reserve_outside_roll_does_not_enable_building(self):
        for lot in GROUPS[0]:
            self.game.owners[lot] = self.player.id
        for phase in ("roll", "buy", "auction", "reply"):
            with self.subTest(phase=phase):
                self.game.phase = phase
                self.assertEqual(self.bot._build_need(self.game, self.player), 50)
                if phase != "roll":
                    self.assertEqual(self.game.developable(self.player), [])
        self.game.mortgaged[1] = True
        self.assertEqual(self.bot._build_need(self.game, self.player), 0)

    def test_preserve_house_budget_when_buying(self):
        for lot in GROUPS[0]:
            self.game.owners[lot] = self.player.id
        self.game.phase = "buy"
        self.player.pos = 6
        self.player.cash = BOARD[6].price + 25
        self.assertEqual(self.bot.choose_action(self.game), {"type": "auction"})
        self.player.cash += 50
        self.assertEqual(self.bot.choose_action(self.game), {"type": "buy"})

    def test_sell_spare_lot_to_pay_for_building(self):
        for i in (*GROUPS[0], 6):
            self.game.owners[i] = self.player.id
        self.player.cash = 0
        sale = self.bot.choose_action(self.game)
        self.assertEqual(sale, {"type": "sell", "lot": 6, "buyer": 1, "price": BOARD[6].price})
        self.assertTrue(self.game.apply(sale))
        self.assertTrue(self.game.apply({"type": "accept"}))
        build = self.bot.choose_action(self.game)
        self.assertEqual(build["type"], "build")
        self.assertTrue(self.game.apply(build))

    def test_sale_checks_buyer_and_does_not_repeat_rejections(self):
        for i in (*GROUPS[0], 6):
            self.game.owners[i] = self.player.id
        self.player.cash = 0
        self.game.players[1].cash = BOARD[6].price - 1
        self.assertNotEqual(self.bot.choose_action(self.game)["type"], "sell")
        self.game.players[1].cash += 1
        self.game.owners[8] = self.game.owners[9] = 1
        self.assertNotEqual(self.bot.choose_action(self.game)["type"], "sell")
        self.game.owners[8] = self.game.owners[9] = -1
        self.assertTrue(self.game.apply(self.bot.choose_action(self.game)))
        self.assertTrue(self.game.apply({"type": "reject"}))
        self.assertNotEqual(self.bot.choose_action(self.game)["type"], "sell")
        self.game.trade_count = 0
        self.game.sent_trades.clear()
        self.assertNotEqual(self.bot.choose_action(self.game)["type"], "sell")


class IntegrationTests(unittest.TestCase):
    def test_experienced_and_llm_fallback_still_available(self):
        experienced = BotConfig("E", "experienced", {}).create(0, 42)
        llm = BotConfig("B", "llm", {"max_requests": 0}).create(1, 42)
        self.assertIsInstance(experienced.strategy, ExperiencedBot)
        self.assertIsInstance(llm.strategy.fallback_bot, ExperiencedBot)

    def test_example_lineups(self):
        root = Path(__file__).resolve().parents[1]
        for folder in (root, root / "tournaments" / "tournament"):
            with (folder / "tournament.toml").open("rb") as f:
                config = tomllib.load(f)["config"]
            for seat, item in enumerate(config["bots"]):
                bot = BotConfig(item["name"], item["class"], item.get("config", {}))
                bot.create(seat, config["seed_start"])
