"""Игровые и исследовательские проверки без обращения к платному API."""

import json
import os
import unittest
from collections import Counter
from unittest.mock import patch

import engine
from bots import math_bot
from bots.bots import BotConfig
from bots.strategy_agent import PROFILES
from bots.strategy_agent.market import valid
from experiments.strategy_agent.benchmark import run, tasks
from experiments.strategy_agent.openrouter import Router
from experiments.strategy_agent.search import observation
from experiments.strategy_agent.select_plan import select
from experiments.strategy_agent.simulation import ROOT, chosen, play_trial
from play import catalog, new_session


def table(*codes):
    players = [BotConfig(f"Бот {i}", code, {}).create(i, 42) for i, code in enumerate(codes)]
    return engine.Game(players, seed=42, record=False)


class StrategyTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(engine, "ROUND_LIMIT", engine.ROUND_LIMIT))
        self.enterContext(patch.object(math_bot, "ROUND_LIMIT", math_bot.ROUND_LIMIT))

    def test_registration_and_mixed_web_game(self):
        self.assertTrue(
            {"strategy_sonnet", "strategy_auto", "scout", "arena"} <= catalog()["bots"].keys()
        )
        session = new_session(
            {
                "bots": ["strategy_sonnet", "arena", "build"],
                "bot_params": {"reserve": 150},
                "seed": 42,
            }
        )
        g = session.game
        bot = g.players[1]
        bot.strategy.prepare(g, bot)
        self.assertEqual(bot.strategy.table, "XAMB")
        self.assertEqual(bot.strategy.player.handles, {0: "guest", 2: "P3", 3: "P1"})
        self.assertNotIn("guest", PROFILES["XAMB"]["hybrid"]["ask"])

    def test_roles_do_not_depend_on_names(self):
        g = table("strategy_sonnet", "build", "math", "arena")
        g.players[1].name = "Арена"
        g.players[2].name = "P3"
        agent = g.actor.strategy
        agent.prepare(g, g.actor)
        self.assertEqual(agent.player.handles, {1: "P1", 2: "P2", 3: "P3"})

    def test_plan_caps_price_and_does_not_repeat_rejected_offer(self):
        g = table("strategy_sonnet", "build", "math", "arena")
        g.owners[1] = 0
        face = engine.BOARD[1].price
        g.players[3].cash = face * 2 + 1
        proposal = g.actor.choose_action(g)
        self.assertEqual(proposal, {"type": "sell", "lot": 1, "buyer": 3, "price": face * 2 + 1})
        self.assertTrue(g.apply(proposal))
        self.assertTrue(g.apply({"type": "reject"}))
        self.assertNotEqual(g.actor.choose_action(g)["type"], "sell")

    def test_no_sale_below_floor_or_from_completed_group(self):
        g = table("strategy_sonnet", "build", "math", "arena")
        g.owners[1] = 0
        g.players[3].cash = engine.BOARD[1].price * 2 - 1
        self.assertNotEqual(g.actor.choose_action(g)["type"], "sell")
        g.players[3].cash = 1500
        for lot in engine.GROUPS[engine.BOARD[1].group]:
            g.owners[lot] = 0
        self.assertNotEqual(g.actor.choose_action(g)["type"], "sell")

    def test_rejects_bad_plans(self):
        for plan in [
            {"code": "pass"},
            {"ask": {"P1": {"single": [500, 300]}}},
            {"pace": True},
            {"source": {"P1": {"open": 500}}},
            {"ask": {"other": {}}},
        ]:
            with self.subTest(plan=plan), self.assertRaises(ValueError):
                valid(plan, ["P1"])

    def test_frozen_winners_and_recorded_plans(self):
        archive = json.loads((ROOT / "selection.json").read_text(encoding="utf-8"))
        trials = json.loads((ROOT / "trials.json").read_text(encoding="utf-8"))
        for t, profile in PROFILES.items():
            for method, group in [("hybrid", "study"), ("numeric", "evo")]:
                self.assertEqual(select(archive[t]["library"], group)["plan"], profile[method])
            for trial in trials[t]:
                valid(trial["plan"], profile["names"].values())
            self.assertIn(profile["hybrid"], [trial["plan"] for trial in trials[t]])

    def test_symmetric_seating(self):
        jobs = list(tasks("direct", 24))
        self.assertEqual(len(jobs), 6 * 48)
        self.assertEqual(set(Counter(j[2] for j in jobs).values()), {2})
        for a, b in zip(jobs[::2], jobs[1::2], strict=True):
            self.assertEqual(a[:2], b[:2])
            self.assertEqual(a[2].translate(str.maketrans("XY", "YX")), b[2])

    @patch("httpx.post", side_effect=AssertionError("В игре не нужен OpenRouter"))
    def test_offline_simulation_matches_regular_game(self, post):
        for order in ["XAMB", "EMX", "EXA", "BXEM"]:
            seed = 92401
            t = {"XAMB": "XAMB", "EMX": "XEM", "EXA": "XAE", "BXEM": "XEMB"}[order]
            result = run((t, seed, order, 100, "X"))
            trial = play_trial((t, seed, order, PROFILES[t]["hybrid"]))
            self.assertEqual(trial["score"], result["score"])
            self.assertEqual(trial["bought"], result["bought"])
        post.assert_not_called()

    def test_blind_feedback_and_tie_break(self):
        history = [
            {"plan": {}, "result": {"wins": 20, "place": 2, "offers": 0}},
            {"plan": {"pace": 1}, "result": {"wins": 20, "place": 1.9, "offers": 3}},
        ]
        self.assertEqual(chosen(history), 1)
        self.assertIn("result", observation("XEM", history)["earlier"][0])
        self.assertNotIn("result", observation("XEM", history, True)["earlier"][0])

    @patch.dict(os.environ, {"OPENROUTER_API_KEY": "fake-test-key"})
    @patch("httpx.post")
    def test_live_budget_guard_and_response(self, post):
        self.assertEqual(Router(0.00001).propose({})["tool"], "stop")
        post.assert_not_called()
        post.return_value.json.return_value = {
            "usage": {"cost": 0.012},
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": '{"tool":"simulate","plan":{"pace":1}}'},
                }
            ],
        }
        router = Router(0.5)
        self.assertEqual(router.propose({})["plan"], {"pace": 1})
        self.assertAlmostEqual(router.spent, 0.012)
        post.assert_called_once()
