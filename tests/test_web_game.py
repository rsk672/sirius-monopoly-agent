"""Публичная партия не требует ключа, запусков турнира и браузера."""
import unittest
from unittest.mock import patch

from play import handle_web_api, sessions


class WebGameTests(unittest.TestCase):
    def start(self, bots, **opts):
        self.state = handle_web_api("/api/new", {"bots": bots, **opts})
        self.key = self.state["game_id"]
        self.addCleanup(sessions.pop, self.key)
        self.session = sessions[self.key]
        self.game = self.session.game

    def send(self, path, **body):
        return handle_web_api("/api/" + path, {
            "game_id": self.key, "version": self.session.version, **body,
        })

    def test_public_api_has_no_tournaments_seed_or_bot_params(self):
        for path, data in [
            ("tournament", {"bots": ["simple"], "round_count": 1}),
            ("new", {"bots": ["simple"], "seed": 42}),
            ("new", {"bots": ["simple"], "bot_params": {"reserve": 500}}),
            ("new", {"bots": ["simple"], "player_names": ["Артём", "артём"]}),
        ]:
            with self.subTest(path=path, data=data), self.assertRaises(ValueError):
                handle_web_api("/api/" + path, data)

    @patch("play.randbits", return_value=123)
    def test_random_game_and_individual_names(self, random_seed):
        self.start(["simple", "simple"], player_names=[" Саша ", None, "Миша"])
        random_seed.assert_called_once_with(32)
        self.assertEqual(self.game.seed, 123)
        self.assertNotIn("seed", self.state)
        self.assertEqual([p["name"] for p in self.state["players"]], ["Саша", "Простой бот 1", "Миша"])

    @patch("play.llm_available", return_value=False)
    def test_missing_key_before_game(self, available):
        with self.assertRaisesRegex(ValueError, "недоступен"):
            self.start(["llm"])

    @patch("play.llm_available", return_value=True)
    def test_private_prompts_and_optional_replacement_on_error(self, available):
        self.start(["llm", "llm"], llm_options=[{"style": "Строй дома"}, {"style": "Собирай вокзалы"}])
        first, second = self.game.players[1:]
        self.assertEqual(first.strategy.style, "Строй дома")
        self.assertEqual(second.strategy.style, "Собирай вокзалы")
        self.assertNotIn("Строй дома", str(self.state))
        self.game.active = 1
        with self.assertRaises(ValueError):
            self.send("advance", replace_agent=True)
        with patch.object(first.strategy, "choose_action", side_effect=ValueError("API")):
            with self.assertRaisesRegex(ValueError, "API"):
                self.send("advance")
        self.assertEqual(self.session.version, 0)
        state = self.send("advance", replace_agent=True)
        self.assertEqual(state["version"], 1)
        self.assertEqual(state["players"][1]["replacement"], "Опытный бот")
        self.assertEqual(second.strategy.style, "Собирай вокзалы")

    @patch("play.llm_available", return_value=True)
    def test_custom_names_keep_bot_and_preset_without_the_prompt(self, _available):
        self.start(["math", "llm", "simple"], player_names=[None, "Ада", "Лёва"],
                   llm_options=[None, {"preset": "rail", "style": "Мой закрытый текст"}, None])
        human, math, agent, simple = self.state["players"]
        self.assertNotIn("bot_name", human)
        self.assertEqual((math["name"], math["bot_name"]), ("Ада", "Математический бот"))
        self.assertEqual((agent["name"], agent["bot_name"], agent["preset"]),
                         ("Лёва", "ИИ-агент (LLM)", "rail"))
        self.assertNotIn("bot_name", simple)
        self.assertNotIn("Мой закрытый текст", str(self.state))
        self.assertEqual(self.send("action", action={"type": "roll"})["players"][1]["bot_name"],
                         math["bot_name"])

    def test_stats_count_only_successful_actions_once(self):
        self.start(["simple"])
        self.assertNotIn("stats", self.state)
        self.game.players[0].pos = 1
        self.game.phase = "buy"
        with self.assertRaises(ValueError):
            self.send("action", action={"type": "accept"})
        bought = self.send("action", action={"type": "buy"})
        self.assertEqual(bought["last_action"], "buy")
        self.assertEqual(self.session.analytics.players[0].buy_opportunities, 1)
        request = {"game_id": self.key, "version": 0, "action": {"type": "buy"}}
        self.assertEqual(handle_web_api("/api/action", request), bought)
        self.game._finish("capital")
        final = handle_web_api("/api/action", request)
        self.assertEqual([row["buys"] for row in final["stats"]], [1, 0])

    def test_accepting_a_mortgaged_lot_still_counts_as_a_deal(self):
        self.start(["simple"])
        self.game.owners[1] = 1
        self.game.mortgaged[1] = True
        self.game.trade = {"lot": 1, "from": 0, "to": 1, "price": 60, "countered": True}
        self.game.phase = "reply"
        state = self.send("action", action={"type": "accept"})
        self.assertEqual(state["last_action"], "accept")
        self.assertEqual(state["phase"], "transfer")
        self.assertEqual(state["owners"][1], 0)
