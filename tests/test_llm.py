import json
import os
import socket
import ssl
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from bots.bots import BotConfig, bot_step
from bots.llm.agent import BASE_PROMPT, decide
from bots.llm.llm_bot import DEFAULT_RESERVE, observe
from bots.llm.tools import rent_risk
from engine import BOARD, START_CASH, Game, Player
from play import handle_api, sessions


def response(**message):
    data = {"choices": [{"message": {"role": "assistant", **message}}]}
    return httpx.Response(200, json=data)


def call_tool(name="rent_risk", **fields):
    return response(content=None, **fields, tool_calls=[{
        "id": "risk-1", "type": "function", "function": {"name": name, "arguments": "{}"},
    }])


class LLMBotTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, OPENROUTER_API_KEY="test-key", clear=True))
        self.env_file = Path(self.enterContext(TemporaryDirectory())) / ".env"
        self.enterContext(patch("bots.llm.agent.ENV_FILE", self.env_file))
        self.http = self.enterContext(patch.object(httpx.HTTPTransport, "handle_request"))
        # Тесты отдельных ходов не расходуют запрос на открытие партии.
        self.bot = BotConfig("LLM", "llm", {"local_reserve": DEFAULT_RESERVE}).create(1, 42)
        self.game = Game([Player(0, "Opponent"), self.bot])
        self.game.active = 1
        self.game.phase = "buy"
        self.bot.pos = 11
        self.bot.cash = BOARD[11].price + 100  # Спорная покупка, нужен запрос.

    def new_game(self, **params):
        state = handle_api("/api/new", {"bot": "llm", "seed": 42, **params})
        self.addCleanup(sessions.pop, state["game_id"])
        return state, sessions[state["game_id"]].game

    def test_each_llm_chooses_and_logs_its_reserve_before_play(self):
        self.http.side_effect = [response(content='{"reserve":175}'), response(content='{"reserve":0}')]
        with self.assertLogs("monopoly.llm", "INFO") as logs:
            state, game = self.new_game(bots=["llm", "llm"], bot_params={"reserve": 300, "use_tools": True})
        self.assertEqual(state["version"], 0)
        self.assertIsNone(state["dice"])
        self.assertEqual(len(state["events"]), 2)
        for seat, amount in enumerate((175, 0), 1):
            player = game.players[seat]
            strategy = player.strategy
            self.assertEqual(strategy.local_reserve, amount)
            self.assertEqual(strategy.fallback_bot.base_reserve, amount)
            self.assertEqual(strategy.requests_used, 1)
            event = state["events"][-seat]
            self.assertEqual((event["kind"], event["id"]), ("reserve", seat))
            self.assertIn(f" {amount} $", event["text"])
            self.assertIn("выбрала модель", event["text"])
            self.assertIn(event["text"], " ".join(logs.output))
            request = json.loads(self.http.call_args_list[seat - 1].args[0].content)
            self.assertNotIn("tools", request)
            opening = json.loads(request["messages"][1]["content"])
            self.assertEqual(opening["starting_cash"], START_CASH)
            self.assertEqual((opening["players"], opening["seat"]), (3, seat))
            self.assertNotIn(player.name, str(opening))
            self.assertNotIn("seed", opening)
            local = strategy.fallback_bot
            strategy.start_game(game, player)
            self.assertIs(strategy.fallback_bot, local)

        # 100 $ после покупки меньше выбранного резерва, но больше старых 50 $.
        game.active, game.phase = 1, "buy"
        player = game.actor
        player.pos, player.cash = 11, BOARD[11].price + 100
        self.assertEqual(player.choose_action(game), {"type": "auction"})
        self.assertIn("меньше резерва", player.strategy.last_diagnostic["skipped"])
        self.assertEqual(self.http.call_count, 2)
        self.assertEqual(len(game.events), 2)

    def test_bad_reserve_falls_back_once_and_counts_against_limit(self):
        self.env_file.write_text("OPENROUTER_MAX_REQUESTS=1")
        for value in (True, -1, 1.5, 75.0, "75", START_CASH + 1, None):
            with self.subTest(value=value), self.assertLogs("monopoly.llm", "ERROR"):
                self.http.return_value = response(content=json.dumps({"reserve": value}))
                state, game = self.new_game()
                event = state["events"][0]["text"]
                self.assertIn("по умолчанию", event)
                self.assertIn("целым числом", event)
                game.active, game.phase = 1, "buy"
                player = game.actor
                player.pos, player.cash = 11, BOARD[11].price + 100
                self.assertEqual(player.strategy.fallback_bot.base_reserve, DEFAULT_RESERVE)
                self.assertEqual(player.choose_action(game), {"type": "buy"})
                self.assertIn("лимит", player.strategy.last_diagnostic["skipped"])
                self.assertEqual(player.strategy.requests_used, 1)
                self.assertEqual(player.strategy.fallback_count, 0)
                self.assertEqual(len(game.events), 1)
                self.http.assert_called_once()
                self.http.reset_mock()

    def test_reserve_offline_and_timeout(self):
        os.environ.pop("OPENROUTER_API_KEY")
        for limit, reason in [(3, "Нет OPENROUTER_API_KEY"), (0, "лимит")]:
            self.env_file.write_text(f"OPENROUTER_MAX_REQUESTS={limit}")
            state, game = self.new_game()
            self.assertIn(reason, state["events"][0]["text"])
            self.assertEqual(game.players[1].strategy.local_reserve, DEFAULT_RESERVE)
            self.assertEqual(game.players[1].strategy.requests_used, 0)
        self.http.assert_not_called()
        self.env_file.write_text("OPENROUTER_API_KEY=test-key")
        self.http.side_effect = TimeoutError()
        with self.assertLogs("monopoly.llm", "ERROR"):
            state, game = self.new_game()
        self.assertIn("Тайм-аут", state["events"][0]["text"])
        self.assertNotIn("test-key", json.dumps(state))
        game.active = 1
        self.assertEqual(bot_step(game), {"type": "roll"})
        self.http.assert_called_once()

    def test_tournament_chooses_reserve_for_each_game(self):
        from tournament import play_game
        self.env_file.write_text("OPENROUTER_MAX_REQUESTS=1")
        bots = [BotConfig("LLM", "llm", {}), BotConfig("B", "simple", {})]
        self.http.side_effect = [response(content='{"reserve":90}'), response(content='{"reserve":125}')]
        with patch("engine.ROUND_LIMIT", 1), self.assertLogs("monopoly.llm", "INFO"):
            for amount in (90, 125):
                entries = []
                play_game(bots, 42, logger=entries.append)
                self.assertEqual(entries[0].category, "reserve")
                self.assertEqual(entries[0].reserve, amount)
                self.assertEqual(sum(e.category == "reserve" for e in entries), 1)
        self.assertEqual(self.http.call_count, 2)

    def test_key_changes_without_restart(self):
        view = observe(self.game)
        self.http.side_effect = lambda *a, **kw: response(content='{"choice":0}')
        self.env_file.write_text("OPENROUTER_API_KEY=first")
        decide(view)
        self.assertEqual(self.http.call_args.args[0].headers["Authorization"], "Bearer test-key")
        os.environ.pop("OPENROUTER_API_KEY")
        for key in ("first", "second"):
            self.env_file.write_text(f'OPENROUTER_API_KEY="{key}"')
            self.assertEqual(decide(view), {"type": "buy"})
            request = self.http.call_args.args[0]
            self.assertEqual(request.headers["Authorization"], f"Bearer {key}")
        self.env_file.write_text("OPENROUTER_API_KEY=")
        self.assertIsNone(decide(view))
        self.env_file.unlink()
        self.assertIsNone(decide(view))
        self.assertEqual(self.http.call_count, 3)

    def test_model_and_provider_can_change_between_purchases(self):
        view = observe(self.game)
        self.env_file.write_text(
            "OPENROUTER_MODEL=openai/gpt-oss-20b\n"
            "OPENROUTER_URL=https://example.test/api/v1/chat/completions\n"
            "OPENROUTER_PROVIDER=groq\n"
            "OPENROUTER_REASONING=true\n"
        )
        details = [{"type": "reasoning.encrypted", "data": "opaque-test-data"}]
        self.http.side_effect = [call_tool(reasoning_details=details),
                                 response(content='{"choice":0}'),
                                 response(content='{"choice":1}')]
        self.assertEqual(decide(view, True), {"type": "buy"})
        for call in self.http.call_args_list:
            request = call.args[0]
            self.assertEqual(str(request.url), "https://example.test/api/v1/chat/completions")
            self.assertEqual(request.headers["Authorization"], "Bearer test-key")
            payload = json.loads(request.content)
            self.assertEqual(payload["model"], "openai/gpt-oss-20b")
            self.assertEqual(payload["provider"], {"only": ["groq"], "allow_fallbacks": False})
            self.assertEqual(payload["reasoning"], {"effort": "low", "exclude": True})
            self.assertEqual(payload["max_tokens"], 2048)
            self.assertIn("JSON", payload["messages"][0]["content"])
            self.assertTrue(payload["messages"][0]["content"].startswith(BASE_PROMPT))
            self.assertNotIn("response_format", payload)
        followup = json.loads(self.http.call_args.args[0].content)
        self.assertEqual(followup["messages"][-2]["reasoning_details"], details)

        self.env_file.write_text("OPENROUTER_MODEL=openrouter/free\n")
        self.assertEqual(decide(view), {"type": "auction"})
        request = self.http.call_args.args[0]
        self.assertEqual(str(request.url), "https://openrouter.ai/api/v1/chat/completions")
        payload = json.loads(request.content)
        self.assertEqual(payload["model"], "openrouter/free")
        self.assertNotIn("provider", payload)
        self.assertNotIn("reasoning", payload)
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertIn("JSON", payload["messages"][0]["content"])
        self.assertIn("integer", payload["messages"][0]["content"])
        self.assertIn('{"choice":0} to buy', payload["messages"][0]["content"])
        self.assertIn('{"choice":1} to auction', payload["messages"][0]["content"])

    def test_groq_reserve_roll_and_auction_request_format(self):
        self.env_file.write_text("OPENROUTER_MODEL=openai/gpt-oss-20b\nOPENROUTER_PROVIDER=groq\n"
                                 "OPENROUTER_REASONING=true\nOPENROUTER_MAX_REQUESTS=4\n")
        self.http.side_effect = [response(content='{"reserve":75}'), response(content='{"reserve":125}'),
                                 response(content='{"choice":1}'), response(content='{"max_bid":20}')]
        _, game = self.new_game()
        game.active, game.round = 1, 50
        game.owners[1] = game.owners[3] = 1
        self.assertEqual(bot_step(game), {"type": "build", "lot": 1})
        self.assertEqual(game.players[1].strategy.local_reserve, 125)
        game.active, game.phase, game.players[0].pos = 0, "buy", 11
        self.assertTrue(game.apply({"type": "auction"}))
        self.assertEqual(bot_step(game), {"type": "bid", "amount": 1})
        self.assertEqual(self.http.call_count, 4)
        expected = ("reserve", "reserve", "choice", "max_bid")
        for call, field in zip(self.http.call_args_list, expected):
            payload = json.loads(call.args[0].content)
            self.assertEqual(payload["provider"]["only"], ["groq"])
            self.assertEqual(payload["reasoning"], {"effort": "low", "exclude": True})
            self.assertEqual(payload["max_tokens"], 2048)
            self.assertNotIn("response_format", payload)
            prompt = payload["messages"][0]["content"]
            self.assertTrue(prompt.startswith(BASE_PROMPT))
            self.assertIn("JSON", prompt)
            self.assertIn("integer", prompt)
            self.assertIn(f'"{field}"', prompt)
            self.assertNotIn("tools", payload)

    def test_groq_nested_400_is_actionable_without_exposing_provider_payload(self):
        for as_text in (True, False):
            with self.subTest(as_text=as_text):
                raw = {"error": {"code": "invalid_request_error", "param": "messages",
                                 "message": "messages must contain the word JSON\nBearer test-key",
                                 "failed_generation": "PRIVATE_MODEL_OUTPUT"},
                       "request": "PRIVATE_INPUT"}
                problem = {"message": "Provider returned error", "code": 400,
                           "metadata": {"provider_name": "Groq", "raw": json.dumps(raw) if as_text else raw}}
                self.http.return_value = httpx.Response(400, json={"error": problem})
                with self.assertLogs("monopoly.llm", "ERROR") as logs:
                    self.assertEqual(self.bot.choose_action(self.game), {"type": "buy"})
                line = logs.output[0]
                self.assertIn("HTTP 400", line)
                self.assertIn("messages must contain the word JSON", line)
                self.assertIn("invalid_request_error", line)
                self.assertIn("response_format=json_object", line)
                self.assertIn("tools=False", line)
                report = self.bot.strategy.last_diagnostic
                self.assertIn("явно указать JSON", report["error"])
                self.assertEqual(report["requests"], 1)
                self.assertNotIn("messages must contain", str(report))
                for hidden in ("test-key", "PRIVATE_MODEL_OUTPUT", "PRIVATE_INPUT", "\n"):
                    self.assertNotIn(hidden, line)
                    self.assertNotIn(hidden, str(report))

    def test_fenced_json_still_requires_exact_action(self):
        fence = "```"
        self.http.side_effect = [
            response(content=f'{fence}json\n{{"choice":0}}\n{fence}'),
            response(content=f'{fence}json\n{{"type":"build","lot":3}}\n{fence}'),
            response(content=f'Comment\n{fence}json\n{{"choice":0}}\n{fence}'),
        ]
        self.assertEqual(decide(observe(self.game)), {"type": "buy"})
        with self.assertLogs("monopoly.llm", "ERROR"):
            self.assertIsNone(decide(observe(self.game)))
            self.assertIsNone(decide(observe(self.game)))

    def test_inline_400_and_malformed_provider_metadata(self):
        for raw, expected in [
            ({"error": {"code": "json_validate_failed"}}, "корректный JSON"),
            ({"error": {"message": "unsupported reasoning_format"}}, "OPENROUTER_REASONING"),
            ("unsupported response_format", "формат ответа"),
            ("<HTML>private proxy page", "не передал точную причину"),
            (None, "Запрос отклонён"),
        ]:
            with self.subTest(raw=raw):
                problem = {"code": 400, "message": "Provider returned error", "metadata": {"raw": raw}}
                self.http.return_value = httpx.Response(200, json={"error": problem})
                report = {}
                with self.assertLogs("monopoly.llm", "ERROR") as logs:
                    self.assertIsNone(decide(observe(self.game), report=report))
                self.assertIn(expected, report["error"])
                self.assertNotIn("private proxy page", logs.output[0])

    def test_reject_insecure_url_before_sending_key(self):
        self.env_file.write_text("OPENROUTER_URL=http://example.test/")
        with self.assertLogs("monopoly.llm", level="ERROR"):
            self.assertIsNone(decide(observe(self.game)))
        self.http.assert_not_called()

    def test_base_url_and_legacy_endpoint_resolve_to_one_chat_path(self):
        for suffix in ("", "/", "/chat/completions", "/chat/completions/"):
            with self.subTest(suffix=suffix):
                self.env_file.write_text("OPENROUTER_URL=https://example.test/api/v1" + suffix)
                self.http.return_value = response(content='{"choice":0}')
                self.assertEqual(decide(observe(self.game)), {"type": "buy"})
                request = self.http.call_args.args[0]
                self.assertEqual(str(request.url), "https://example.test/api/v1/chat/completions")
                self.assertEqual(request.method, "POST")

    def test_bad_port_or_redirect_does_not_send_key_to_another_host(self):
        self.env_file.write_text("OPENROUTER_URL=https://example.test:BAD")
        with self.assertLogs("monopoly.llm", "ERROR"):
            self.assertIsNone(decide(observe(self.game)))
        self.http.assert_not_called()
        self.env_file.write_text("OPENROUTER_URL=https://example.test/api/v1")
        self.http.return_value = httpx.Response(307, headers={"Location": "https://other.test/"})
        with self.assertLogs("monopoly.llm", "ERROR"):
            self.assertIsNone(decide(observe(self.game)))
        self.http.assert_called_once()

    def test_missing_sdk_uses_local_bot(self):
        with patch.dict("sys.modules", {"openai": None}), self.assertLogs("monopoly.llm", "ERROR") as events:
            self.assertEqual(bot_step(self.game), {"type": "buy"})
        self.assertIn("requirements.txt", self.bot.strategy.last_diagnostic["error"])
        self.assertIn("Python ", " ".join(events.output))
        self.assertIn("openai", " ".join(events.output))
        self.assertEqual(self.bot.strategy.requests_used, 0)
        self.http.assert_not_called()

    def test_public_view_and_rent_risk(self):
        self.bot.pos = 12
        self.bot.cash = BOARD[12].price + 40
        for lot in (16, 18, 19):
            self.game.owners[lot] = 0
        self.game.levels[19] = 1
        self.game.owners[14] = 0
        self.game.mortgaged[14] = True
        self.game.owners[21] = 1
        self.game.owners[5] = 0
        view = observe(self.game)
        self.assertEqual(view["lot"]["group"], BOARD[12].group)
        self.assertEqual(view["board_size"], len(BOARD))
        self.assertEqual(view["other_properties"][0]["id"], 5)
        for private in ("Opponent", "strategy", "rng", "seed"):
            self.assertNotIn(private, json.dumps(view))
        self.assertEqual(rent_risk(view), {"cash_after_buy": 40, "bad_rolls": 6, "total_rolls": 36})

    def test_pass_start_and_exact_cash(self):
        self.bot.pos = 37
        self.bot.cash = BOARD[37].price + 50
        view = observe(self.game)
        view["owned_streets"] = [{"id": 3, "owner": 0, "rent": 250}]
        self.assertEqual(rent_risk(view)["bad_rolls"], 0)
        view["owned_streets"][0]["rent"] = 251
        self.assertEqual(rent_risk(view)["bad_rolls"], 5)

    def test_offline_uses_risk(self):
        os.environ.pop("OPENROUTER_API_KEY")
        self.bot.cash = BOARD[11].price + 60
        for lot in (16, 18, 19):
            self.game.owners[lot] = 0
        self.game.levels[18] = 1
        self.assertEqual(bot_step(self.game), {"type": "auction"})
        self.http.assert_not_called()
        self.assertEqual(self.bot.strategy.fallback_count, 1)

    def test_unavailable_purchase_and_regular_turn_skip_model(self):
        self.bot.cash = 0
        self.assertEqual(bot_step(self.game), {"type": "auction"})
        self.game = Game([Player(0, "Opponent"), self.bot])
        self.game.active = 1
        self.assertEqual(bot_step(self.game), {"type": "roll"})
        self.http.assert_not_called()
        self.assertEqual(self.bot.strategy.fallback_count, 0)

    def test_plain_decision_reaches_engine(self):
        self.http.return_value = response(content='{"choice":1}')
        view = observe(self.game)
        with self.assertLogs("monopoly.llm", "INFO") as events:
            self.assertEqual(bot_step(self.game), {"type": "auction"})
        output = " ".join(events.output)
        self.assertIn("запрос к OpenRouter", output)
        self.assertNotIn("тайм-аут", output.lower())
        self.assertEqual(self.game.phase, "auction")
        request = self.http.call_args.args[0]
        payload = json.loads(request.content)
        content = payload["messages"][1]["content"]
        summary = json.loads(content)
        self.assertEqual(summary["price"], view["lot"]["price"])
        self.assertEqual(summary["cash_after"], 100)
        self.assertEqual(summary["bad_rolls"], rent_risk(view)["bad_rolls"])
        self.assertNotIn("players", summary)
        self.assertNotIn("owned_streets", summary)
        self.assertLess(len(content), len(json.dumps(view)))
        self.assertNotIn("tools", payload)
        self.assertNotIn(b"test-key", request.content)
        self.assertEqual(self.bot.strategy.fallback_count, 0)

    def test_tools_can_be_enabled_from_env_for_a_browser_game(self):
        self.env_file.write_text("OPENROUTER_USE_TOOLS=true")
        self.http.side_effect = [response(content='{"reserve":50}'), call_tool("get_board_state"),
                                 response(content='{"choice":0}')]
        _, game = self.new_game()
        game.active, game.phase = 1, "buy"
        game.actor.pos, game.actor.cash = 11, 240
        self.assertEqual(bot_step(game), {"type": "buy"})
        _, first, second = [json.loads(c.args[0].content) for c in self.http.call_args_list]
        self.assertEqual([t["function"]["name"] for t in first["tools"]],
                         ["rent_risk", "analyze_opponent", "get_board_state"])
        self.assertEqual(json.loads(first["messages"][-1]["content"])["rival_cash"], {"0": START_CASH})
        self.assertEqual(len(json.loads(second["messages"][-1]["content"])["tiles"]), len(BOARD))
        self.assertEqual(game.players[1].strategy.requests_used, 3)

    def test_tool_result_and_fresh_history(self):
        self.bot.strategy.use_tools = True
        self.http.side_effect = [call_tool(), response(content='{"choice":0}'),
                                 response(content='{"choice":1}')]
        view = observe(self.game)
        view["reserve"] = self.bot.strategy.local_reserve
        self.assertEqual(bot_step(self.game), {"type": "buy"})
        self.assertEqual(self.game.owners[11], 1)
        self.assertEqual(self.bot.cash, 100)
        self.assertEqual(decide(view, True), {"type": "auction"})
        first, second, third = [json.loads(c.args[0].content) for c in self.http.call_args_list]
        self.assertEqual(first["tools"][0]["function"]["name"], "rent_risk")
        result = second["messages"][-1]
        self.assertEqual(result["role"], "tool")
        self.assertEqual(result["tool_call_id"], "risk-1")
        self.assertEqual(json.loads(result["content"]), rent_risk(view))
        self.assertEqual(first["messages"], third["messages"])

    def test_unknown_or_repeated_tool_is_not_executed(self):
        self.http.side_effect = [call_tool("unknown"), call_tool(), call_tool()]
        for _ in range(2):
            self.assertIsNone(decide(observe(self.game), True))
        self.assertEqual(self.http.call_count, 3)

    def test_errors_use_legal_fallback(self):
        self.env_file.write_text("OPENROUTER_MAX_REQUESTS=4")
        self.http.side_effect = [TimeoutError(), response(content="не JSON"),
                                 response(content='{"type":"build","lot":1}'),
                                 response(content='{"choice":1,"extra":1}')]
        with self.assertLogs("monopoly.llm", level="ERROR"):
            for _ in range(4):
                self.assertEqual(self.bot.choose_action(self.game), {"type": "buy"})
        self.assertEqual(self.bot.strategy.fallback_count, 4)

    def test_http_diagnostics_repeat_and_redact(self):
        def limited(*args, **kwargs):
            body = {"error": {"message": "Daily limit hit\nBearer test-key",
                              "metadata": {"raw": "private provider data"}}}
            return httpx.Response(429, headers={"Retry-After": "42"}, json=body)

        self.http.side_effect = limited
        with self.assertLogs("monopoly.llm", "ERROR") as events:
            for _ in range(2):
                self.assertIsNone(decide(observe(self.game)))
        self.assertEqual(len(events.output), 2)
        self.assertEqual(self.http.call_count, 2)  # Без неучтённых повторов SDK.
        for line in events.output:
            for expected in ("HTTP 429", "Daily limit hit", "42 с", "клетка 11"):
                self.assertIn(expected, line)
            for hidden in ("test-key", "private provider data", "\n"):
                self.assertNotIn(hidden, line)

    def test_timeout_and_network_errors(self):
        self.env_file.write_text("OPENROUTER_TIMEOUT=17")
        for reason, expected in [(TimeoutError(), "Тайм-аут 17 с"),
                                 (httpx.ReadTimeout("timeout"), "Тайм-аут 17 с"),
                                 (socket.gaierror(), "DNS"),
                                 (ssl.SSLCertVerificationError(), "сертификат TLS")]:
            with self.subTest(reason=reason), self.assertLogs("monopoly.llm", "ERROR") as events:
                self.http.side_effect = reason
                self.assertIsNone(decide(observe(self.game)))
                self.assertEqual(self.http.call_args.args[0].extensions["timeout"]["read"], 17)
                self.assertIn(expected, events.output[0])

    def test_response_errors_identify_the_stage(self):
        cases = [
            (b"<html>proxy</html>", "Сервер вернул не JSON"),
            (b'{"error":{"code":401,"message":"invalid"}}', "код API 401"),
            (b'{"choices":[{"error":{"code":402}}]}', "код API 402"),
            (b'{"choices":[]}', "choices[0]"),
            (b'{"choices":[null]}', "choices[0]"),
            (b'{"choices":[{"message":"wrong"}]}', "choices[0].message"),
            (b'{"choices":[{"finish_reason":"length"}]}', "лимиту токенов"),
            (b'{"choices":[{"message":{"content":null}}]}', "Пустой ответ модели"),
        ]
        for body, expected in cases:
            with self.subTest(expected=expected), self.assertLogs("monopoly.llm", "ERROR") as events:
                self.http.return_value = httpx.Response(200, content=body, headers={"Content-Type": "application/json"})
                self.assertIsNone(decide(observe(self.game)))
                self.assertIn(expected, events.output[0])

    def test_groq_token_limit_can_change_between_moves(self):
        settings = "OPENROUTER_MODEL=openai/gpt-oss-20b\nOPENROUTER_PROVIDER=groq\n"
        self.http.side_effect = lambda *a, **kw: response(content='{"choice":0}')
        for limit in (512, 2048):
            self.env_file.write_text(settings + f"OPENROUTER_MAX_TOKENS={limit}\n")
            self.assertEqual(decide(observe(self.game)), {"type": "buy"})
            payload = json.loads(self.http.call_args.args[0].content)
            self.assertEqual(payload["max_tokens"], limit)
            self.assertEqual(payload["reasoning"], {"effort": "low", "exclude": True})
            self.assertNotIn("response_format", payload)
        self.env_file.write_text("OPENROUTER_MAX_TOKENS=-1\n")
        with self.assertLogs("monopoly.llm", "ERROR") as events:
            self.assertIsNone(decide(observe(self.game)))
        self.assertIn("OPENROUTER_MAX_TOKENS", events.output[0])
        self.assertEqual(self.http.call_count, 2)

    def test_complete_action_at_token_limit_is_validated_normally(self):
        self.env_file.write_text("OPENROUTER_REASONING=true\nOPENROUTER_MAX_TOKENS=1024")
        message = {"content": '{"choice":1}', "reasoning": "private text"}
        body = {"choices": [{"finish_reason": "length", "message": message}],
                "usage": {"total_tokens": 1124, "completion_tokens": 1024,
                          "completion_tokens_details": {"reasoning_tokens": 1018}}}
        self.http.return_value = httpx.Response(200, json=body)
        with self.assertLogs("monopoly.llm", "INFO") as events:
            self.assertEqual(bot_step(self.game), {"type": "auction"})
        report = self.bot.strategy.last_diagnostic
        self.assertEqual(report["reasoning_tokens"], 1018)
        self.assertEqual(report["tokens"], 1124)
        self.assertNotIn("error", report)
        self.assertNotIn("private text", str(report) + str(events.output))
        self.assertEqual(self.bot.strategy.failed_requests, 0)
        self.http.assert_called_once()

    def test_incomplete_or_illegal_action_at_limit_stays_local(self):
        self.env_file.write_text("OPENROUTER_MAX_REQUESTS=8\nOPENROUTER_MAX_TOKENS=1024")
        for index, content in enumerate((None, '{"choice":', '{"choice":1,"extra":1}',
                                        '{"type":"build","lot":1}'), 1):
            with self.subTest(content=content), self.assertLogs("monopoly.llm", "ERROR") as logs:
                body = {"choices": [{"finish_reason": "length",
                                     "message": {"content": content, "reasoning": '{"choice":1}'}}]}
                self.http.return_value = httpx.Response(200, json=body)
                self.assertEqual(self.bot.choose_action(self.game), {"type": "buy"})
                self.assertIn("max_tokens=1024", logs.output[0])
                self.assertEqual(self.http.call_count, index)
                self.assertEqual(self.bot.strategy.failed_requests, index)

    def test_truncated_tool_never_triggers_a_second_request(self):
        body = call_tool().json()
        body["choices"][0]["finish_reason"] = "length"
        self.http.return_value = httpx.Response(200, json=body)
        with self.assertLogs("monopoly.llm", "ERROR"):
            self.assertIsNone(decide(observe(self.game), use_tools=True))
        self.http.assert_called_once()

    def test_non_integer_purchase_is_never_rounded_or_retried(self):
        for value in ("0.5", "1.0", "1e0", '"1"', '"1/2"', "true", "NaN", "Infinity"):
            with self.subTest(value=value), self.assertLogs("monopoly.llm", "ERROR"):
                self.http.return_value = response(content='{"choice":' + value + '}')
                report = {}
                self.assertIsNone(decide(observe(self.game), report=report))
                self.assertIn("целым числом", report["error"])
                self.assertEqual(report["requests"], 1)
                self.http.assert_called_once()
                self.http.reset_mock()

    def test_error_after_tool_redacts_model_content(self):
        self.http.side_effect = [call_tool(), response(content="private", reasoning="secret")]
        with self.assertLogs("monopoly.llm", "INFO") as events:
            self.assertIsNone(decide(observe(self.game), True))
        output = " ".join(events.output)
        self.assertIn("запрос 2 после rent_risk", output)
        self.assertIn("Ответ модели не является JSON", output)
        self.assertNotIn("private", output)
        self.assertNotIn("secret", output)

    def test_browser_only_gets_diagnostic_for_current_step(self):
        self.http.return_value = response(content='{"reserve":75}')
        new, _ = self.new_game()
        ident = new["game_id"]
        handle_api("/api/action", {"game_id": ident, "version": 0, "action": {"type": "roll"}})

        def advance(version):
            return handle_api("/api/advance", {"game_id": ident, "version": version})

        self.assertNotIn("llm", advance(1))
        sessions[ident].game.players[1].cash = BOARD[11].price + 100
        self.http.return_value = httpx.Response(200, json={"error": {"code": 401, "message": "private test-key"}})
        with self.assertLogs("monopoly.llm", "INFO") as events:
            result = advance(2)
        self.assertIn("Локальный бот", events.output[-1])
        self.assertEqual(result["llm"]["action"], "buy")
        self.assertIn("401", result["llm"]["error"])
        self.assertNotIn("test-key", json.dumps(result))
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(result, advance(2))
        self.assertEqual(self.http.call_count, 2)
        payload = json.loads(self.http.call_args.args[0].content)
        self.assertEqual(json.loads(payload["messages"][1]["content"])["reserve"], 75)
        self.assertEqual(result["llm"]["requests_used"], 2)
        after = handle_api("/api/action", {"game_id": ident, "version": 3, "action": {"type": "roll"}})
        self.assertNotIn("llm", after)

    def test_same_local_strategy_for_turns_and_fallback(self):
        strategy = self.bot.strategy
        strategy.start_game(self.game, self.bot)
        local = strategy.fallback_bot
        with patch.object(local, "choose_action", return_value={"type": "roll"}) as choose:
            self.game.phase = "roll"
            self.assertEqual(strategy.choose_action(self.game), {"type": "roll"})
            self.http.assert_not_called()
            self.game.phase = "buy"
            choose.return_value = {"type": "auction"}
            self.http.side_effect = TimeoutError()
            with self.assertLogs("monopoly.llm", "ERROR"):
                self.assertEqual(strategy.choose_action(self.game), {"type": "auction"})
            self.assertEqual(choose.call_count, 2)
            self.assertEqual(strategy.fallback_count, 1)
            self.http.assert_called_once()

    def test_single_choice_never_uses_model(self):
        for kind in ("auction", "buy"):
            with self.subTest(kind=kind), patch.object(self.game, "actions", return_value=[kind]):
                self.assertEqual(self.bot.choose_action(self.game), {"type": kind})
                self.assertEqual(decide(observe(self.game)), {"type": kind})
        self.http.assert_not_called()
        self.assertEqual(self.bot.strategy.fallback_count, 0)

    def test_obvious_purchases_stay_local(self):
        for balance, expected in [(1500, "buy"), (BOARD[11].price + 10, "auction")]:
            self.bot.cash = balance
            self.assertEqual(self.bot.choose_action(self.game), {"type": expected})
            self.assertIn("skipped", self.bot.strategy.last_diagnostic)
        self.http.assert_not_called()
        self.assertEqual(self.bot.strategy.requests_used, 0)
        self.assertEqual(self.bot.strategy.fallback_count, 0)

    def test_budget_counts_timeouts_and_resets_per_bot(self):
        self.env_file.write_text("OPENROUTER_MAX_REQUESTS=3")
        self.http.side_effect = TimeoutError()
        with self.assertLogs("monopoly.llm", "ERROR"):
            for _ in range(5):
                self.bot.choose_action(self.game)
        self.assertEqual(self.http.call_count, 3)
        self.assertEqual(self.bot.strategy.fallback_count, 3)
        self.assertIn("лимит", self.bot.strategy.last_diagnostic["skipped"])
        other = BotConfig("LLM", "llm", {}).create(0, 42)
        self.assertEqual(other.strategy.requests_used, 0)

    def test_budget_can_disable_and_reenable_calls(self):
        self.env_file.write_text("OPENROUTER_MAX_REQUESTS=0")
        self.bot.choose_action(self.game)
        self.http.assert_not_called()
        self.assertEqual(self.bot.strategy.fallback_count, 0)
        self.env_file.write_text("OPENROUTER_MAX_REQUESTS=1")
        self.http.return_value = response(content='{"choice":1}')
        self.assertEqual(self.bot.choose_action(self.game), {"type": "auction"})
        self.http.assert_called_once()

    def test_tool_budget_and_token_usage(self):
        self.env_file.write_text("OPENROUTER_MAX_REQUESTS=3")
        self.bot.strategy.use_tools = True
        first = call_tool().json()
        first["usage"] = {"total_tokens": 133}
        second = response(content='{"choice":0}').json()
        second["usage"] = {"total_tokens": 230}
        self.http.side_effect = [httpx.Response(200, json=r) for r in (first, second, second)]
        self.bot.choose_action(self.game)
        self.assertEqual(self.bot.strategy.last_diagnostic["tokens"], 363)
        self.assertEqual(self.bot.strategy.requests_used, 2)
        self.bot.choose_action(self.game)
        payload = json.loads(self.http.call_args.args[0].content)
        self.assertNotIn("tools", payload)
        self.assertIn("bad_rolls", json.loads(payload["messages"][1]["content"]))
        self.bot.choose_action(self.game)
        self.assertEqual(self.http.call_count, 3)
        self.assertEqual(self.bot.strategy.requests_used, 3)

    def test_purchase_through_sdk_respects_disabled_requests(self):
        self.http.return_value = response(content='{"choice":0}')
        self.assertEqual(self.bot.choose_action(self.game), {"type": "buy"})
        self.assertEqual(self.bot.strategy.requests_used, 1)
        self.assertEqual(self.bot.strategy.fallback_count, 0)
        self.http.assert_called_once()
        self.env_file.write_text("OPENROUTER_MAX_REQUESTS=0")
        self.bot.choose_action(self.game)
        self.assertIn("лимит", self.bot.strategy.last_diagnostic["skipped"])
        self.http.assert_called_once()

    def test_local_purchase_is_logged_separately_from_failure(self):
        self.http.return_value = response(content='{"reserve":110}')
        game, _ = self.new_game()
        ident = game["game_id"]
        handle_api("/api/action", {"game_id": ident, "version": 0, "action": {"type": "roll"}})
        handle_api("/api/advance", {"game_id": ident, "version": 1})
        state = handle_api("/api/advance", {"game_id": ident, "version": 2})
        self.assertIn("skipped", state["llm"])
        self.assertNotIn("error", state["llm"])
        self.assertEqual(state["llm"]["requests_used"], 1)
        self.assertEqual(state["owners"][11], 1)
        self.http.assert_called_once()
