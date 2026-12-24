"""Фокусные проверки режима экономии запросов."""

import json
import unittest
from unittest.mock import patch

from engine import Game, Player
from bots.llm import agent
from bots.llm.llm_bot import LLMBot
from bots.llm.state import menu, snapshot
from bots.llm.tools import roll_needs_model


class _Client:
    def __enter__(self):
        return object()

    def __exit__(self, *args):
        pass


class OptimizeRequestsTests(unittest.TestCase):
    def test_flag_validation(self):
        with self.assertRaises(ValueError):
            LLMBot(use_tools=True, optimize_requests=1)

    def test_optimized_roll_without_build_does_not_need_model(self):
        game = Game([Player(0, "Alpha"), Player(1, "Beta")])
        state = snapshot(game)
        self.assertFalse(roll_needs_model(state, menu(game)))

    def test_optimized_decide_sends_no_tools_and_precomputes_builds(self):
        game = Game([Player(0, "Alpha"), Player(1, "Beta")])
        for lot in (1, 3):
            game.owners[lot] = 0
        game.players[0].cash = 1500
        state = snapshot(game)
        options = menu(game)
        report = {}
        captured = {}

        def fake_chat(client, sent, settings, tools, report, **kwargs):
            captured["sent"] = sent
            captured["tools"] = tools
            return {"content": json.dumps({"action": "roll"})}

        with patch("bots.llm.openrouter.open_client", return_value=_Client()), \
                patch("bots.llm.openrouter.chat", side_effect=fake_chat), \
                patch("bots.llm.openrouter.supports_schema", return_value=False):
            result = agent.decide(
                state, options, [], {"OPENROUTER_API_KEY": "test"}, True, 2, report,
                style="", optimize_requests=True,
            )

        self.assertEqual(result, {"type": "roll"})
        self.assertEqual(captured["tools"], [])
        self.assertEqual(report["available_tools"], [])
        payload = json.loads(captured["sent"][1]["content"])
        self.assertIn("comparison", payload["actions"]["build"])
        self.assertIn("hint", payload["actions"]["build"])


if __name__ == "__main__":
    unittest.main()
