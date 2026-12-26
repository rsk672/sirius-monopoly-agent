"""Проверки общего бота для сайта, турниров и обучения."""

import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from bots.arena.bot import ArenaBot
from bots.arena.train import SPACE, play
from bots.bots import BotConfig, bot_step
from engine import STATIONS, Game
from play import new_session


class TestArena(unittest.TestCase):
    def test_web_game(self):
        session = new_session(
            {"seed": 42, "bots": ["arena", "arena"], "bot_params": {"reserve": 100}}
        )
        a, b = [p.strategy for p in session.game.players[1:]]
        self.assertIsInstance(a, ArenaBot)
        self.assertEqual(set(a.params), set(SPACE))
        self.assertIsNot(a.rejected, b.rejected)
        with self.assertRaises(TypeError):
            ArenaBot(model_path="../other.json")

    def test_auction_step(self):
        game = new_session({"seed": 42, "bots": ["arena"]}).game
        player = game.players[1]
        game.phase = "auction"
        game.auction = dict(lot=STATIONS[0], bid=13, leader=0, next=1, dropped=[False, False])
        self.assertEqual(player.strategy.bid(game, player), {"type": "bid", "amount": 23})
        game.auction["bid"] = player.cash - 9
        self.assertEqual(player.strategy.bid(game, player), {"type": "pass"})

    def test_auction_without_purchase_money(self):
        players = [
            BotConfig(name, name, {}).create(i, 111) for i, name in enumerate(("arena", "math"))
        ]
        game = Game(players, 111, record=False)
        game.phase = "buy"
        game.actor.pos = STATIONS[0]
        game.actor.cash = 1
        self.assertEqual(bot_step(game), {"type": "auction"})
        self.assertEqual(game.phase, "auction")
        while game.phase == "auction":
            bot_step(game)
        self.assertNotEqual(game.owners[STATIONS[0]], 0)

    @unittest.skipUnless(
        importlib.util.find_spec("numpy") and importlib.util.find_spec("scipy"),
        "Для обучения нужны зависимости из requirements-arena.txt",
    )
    def test_train_and_play(self):
        with TemporaryDirectory() as folder:
            out = Path(folder) / "smoke"
            subprocess.run(
                [sys.executable, "-m", "bots.arena.learn", str(out), "--quick", "--workers", "2"],
                cwd=Path(__file__).resolve().parents[1],
                stdout=subprocess.DEVNULL,
                check=True,
                timeout=120,
            )
            reward = play((out / "champion.json", None, "A", 7_300_000))
            self.assertGreaterEqual(reward, 0)
            self.assertLessEqual(reward, 1)
