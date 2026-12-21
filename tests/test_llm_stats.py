import io
import json
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.error import HTTPError

from bots.bots import BotConfig
from engine import Game, Player
from game_stats import llm_stats
from play import handle_api, sessions
from tournament import run_tournament, standings


def response(**message):
    return io.BytesIO(json.dumps({"choices": [{"message": message}]}).encode())


class LLMStatsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, OPENROUTER_API_KEY="test-key",
                                     OPENROUTER_MAX_REQUESTS="100", clear=True))
        self.enterContext(patch("bots.llm.agent.ENV_FILE", Path(self.enterContext(TemporaryDirectory())) / ".env"))
        self.http = self.enterContext(patch("bots.llm.agent.urlopen"))
        self.stdout = self.enterContext(redirect_stdout(io.StringIO()))

    def new(self, **params):
        state = handle_api("/api/new", {"bot": "llm", "seed": 42, **params})
        ident = state["game_id"]
        self.addCleanup(sessions.pop, ident)
        return state, sessions[ident].game

    def test_usage_counts_reserve_tool_and_http_failure(self):
        self.http.side_effect = [
            response(content='{"reserve":50}'),
            response(content=None, tool_calls=[{"id": "risk", "type": "function",
                                                "function": {"name": "rent_risk", "arguments": "{}"}}]),
            HTTPError("https://example.test", 400, "Bad request", {}, io.BytesIO(b'{}')),
        ]
        initial, game = self.new(bot_params={"use_tools": True})
        self.assertNotIn("llm", initial["players"][0])
        self.assertEqual(initial["players"][1]["llm"], {"requests": 1, "errors": 0, "result": None})
        game.active, game.phase = 1, "buy"
        game.actor.pos, game.actor.cash = 11, 240
        with self.assertLogs("monopoly.llm", "ERROR"):
            state = handle_api("/api/advance", {"game_id": initial["game_id"], "version": 0})
        self.assertEqual(state["players"][1]["llm"]["requests"], 3)
        self.assertEqual(state["players"][1]["llm"]["errors"], 1)
        self.assertEqual(initial["players"][1]["llm"]["requests"], 1)
        self.assertEqual(self.http.call_count, 3)

    def test_last_bot_action_announced_once_with_bankruptcy_shortfall(self):
        self.http.side_effect = TimeoutError()
        with self.assertLogs("monopoly.llm", "INFO") as logs:
            initial, game = self.new()
            game.active = 1
            game.actor.cash = 25
            game.round = 19
            # Первый бросок при seed 42 приводит на «Шанс», затем на налог 200 $.
            request = {"game_id": initial["game_id"], "version": 0}
            final = handle_api("/api/advance", request)
            self.assertEqual(final, handle_api("/api/advance", request))
        self.assertEqual(final["phase"], "end")
        self.assertEqual(final["winner_ids"], [0])
        stats = final["players"][1]["llm"]
        self.assertEqual((stats["requests"], stats["errors"]), (1, 1))
        self.assertIn("налог", stats["result"])
        self.assertIn("19", stats["result"])
        self.assertIn("175 $", stats["result"])
        self.assertEqual(self.stdout.getvalue().count("Партия завершена"), 1)
        self.assertEqual(sum("Итог партии" in line for line in logs.output), 1)
        self.assertEqual([e["kind"] for e in final["events"][:2]], ["end", "bankruptcy"])
        self.assertIn("Вы", final["events"][0]["text"])
        self.http.assert_called_once()

    def test_final_human_action_and_zero_network_usage(self):
        os.environ["OPENROUTER_MAX_REQUESTS"] = "0"
        initial, game = self.new()
        self.assertEqual(initial["players"][1]["llm"]["errors"], 0)
        game.players[0].cash = 0
        with self.assertLogs("monopoly.llm", "INFO") as logs:
            state = handle_api("/api/action", {"game_id": initial["game_id"], "version": 0,
                                               "action": {"type": "roll"}})
        self.assertEqual(state["end_type"], "survival")
        self.assertIn("Победа", state["players"][1]["llm"]["result"])
        self.assertIn("запросов 0", logs.output[-1])
        self.assertEqual(self.stdout.getvalue().count("[GAME]"), 1)
        self.http.assert_not_called()

    def test_early_bankruptcy_is_not_game_over_and_survives_history_truncation(self):
        os.environ["OPENROUTER_MAX_REQUESTS"] = "0"
        initial, game = self.new(bots=["llm", "llm"])
        player = game.players[1]
        game.round, player.cash = 7, 40
        game._transfer(player, 90, game.players[0], "аренда · Арбат")
        game._advance()
        self.assertNotEqual(game.phase, "end")
        self.assertNotIn("[GAME]", self.stdout.getvalue())
        game.events.clear()
        game.round = 200
        game._finish("capital")
        result = llm_stats(game, player)["result"]
        self.assertIn("раунде 7", result)
        self.assertIn("аренда · Арбат", result)
        self.assertIn("50 $", result)
        self.assertIn("отставание 40 $", llm_stats(game, game.players[2])["result"])

    def test_capital_includes_assets_and_draws_are_not_losses(self):
        bot = BotConfig("ИИ", "llm", {}).create(1, 42)
        game = Game([Player(0, "A"), bot])
        game.owners[1] = 1
        bot.cash = 1440
        game._finish("capital")
        self.assertIn("Ничья", llm_stats(game, bot)["result"])
        game = Game([Player(0, "A"), bot])
        game.owners[1] = 1
        bot.cash = 1400
        game._finish("capital")
        self.assertIn("1460 $ против 1500 $", llm_stats(game, bot)["result"])

    def test_tournament_rotation_keeps_totals_per_name_and_game(self):
        os.environ["OPENROUTER_MAX_REQUESTS"] = "1"
        self.http.side_effect = [TimeoutError(), response(content='{"reserve":50}'),
                                 response(content='{"reserve":50}'), TimeoutError()]
        config = {"round_count": 2, "seed_start": 42, "log_round_events": True, "bots": [
            {"name": "A", "class": "llm"}, {"name": "B", "class": "llm"},
        ]}
        with patch("engine.ROUND_LIMIT", 1), self.assertLogs("monopoly.llm", "INFO") as logs:
            games = list(run_tournament(config))
        rows = {r["name"]: r for r in standings(games)}
        self.assertEqual([p.llm_requests for p in games[0].bots], [1, 1])
        for name, errors in (("A", 2), ("B", 0)):
            self.assertEqual(rows[name]["llm_requests"], 2)
            self.assertEqual(rows[name]["llm_errors"], errors)
            self.assertEqual([r["game_id"] for r in rows[name]["llm_games"]], [0, 1])
            self.assertTrue(all(r["result"] for r in rows[name]["llm_games"]))
        self.assertEqual(self.stdout.getvalue().count("Партия завершена"), 2)
        self.assertEqual(sum("Итог партии" in line for line in logs.output), 4)
        self.assertEqual(self.http.call_count, 4)
