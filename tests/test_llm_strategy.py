import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from bots.bots import BotConfig, bot_step, prepare_bots
from bots.llm.agent import BASE_PROMPT
from engine import BOARD, Game, Player


def response(**reply):
    data = {"choices": [{"message": {"content": json.dumps(reply)}}]}
    return httpx.Response(200, json=data)


def tools_response(*calls):
    message = {"role": "assistant", "content": None, "tool_calls": [
        {"id": f"call-{i}", "type": "function",
         "function": {"name": name, "arguments": json.dumps(args)}}
        for i, (name, args) in enumerate(calls)
    ]}
    return httpx.Response(200, json={"choices": [{"finish_reason": "tool_calls", "message": message}]})


def stopped(content=None, tokens=12):
    message = {"content": content, "reasoning": "PRIVATE_MODEL_OUTPUT"}
    data = {"choices": [{"message": message, "finish_reason": "stop"}], "usage": {"total_tokens": tokens}}
    return httpx.Response(200, json=data)


class StrategyTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, OPENROUTER_API_KEY="test-key",
                                     OPENROUTER_MAX_REQUESTS="100", clear=True))
        self.enterContext(patch("bots.llm.agent.ENV_FILE", Path(self.enterContext(TemporaryDirectory())) / ".env"))
        self.http = self.enterContext(patch.object(httpx.HTTPTransport, "handle_request"))
        self.human = Player(0, "HiddenName")
        self.bot = BotConfig("LLM", "llm", {"local_reserve": 75, "use_tools": True}).create(1, 42)
        self.game = Game([self.human, self.bot])
        self.strategy = self.bot.strategy
        prepare_bots(self.game)

    def view(self):
        payload = json.loads(self.http.call_args.args[0].content)
        self.assertTrue(payload["messages"][0]["content"].startswith(BASE_PROMPT))
        content = payload["messages"][1]["content"]
        for hidden in ("HiddenName", "test-key", "seed", "rng", "strategy"):
            self.assertNotIn(hidden, content)
        view = json.loads(content)
        if "phase" in view:
            self.assertNotIn("players", view)
            self.assertIn("get_board_state", [t["function"]["name"] for t in payload["tools"]])
        else:
            self.assertNotIn("tools", payload)  # Пересмотр резерва.
        return view

    def test_roll_tools_share_one_followup_and_use_public_position(self):
        game = self.game
        game.active = self.bot.id
        self.bot.cash = 300
        for lot in (1, 3, 11, 13):
            game.owners[lot] = self.bot.id
        for lot in (5, 14, 37, 39):
            game.owners[lot] = self.human.id
        game.mortgaged[5] = True
        game.levels[37] = 1
        self.human.pos = 7
        self.http.side_effect = [
            tools_response(("calculate_roi", {}), ("analyze_opponent", {"player_id": 0}),
                           ("evaluate_trade", {"choice": 3, "price": 150}), ("get_board_state", {})),
            response(choice=2),
        ]
        self.assertEqual(bot_step(game), {"type": "build", "lot": 3})
        first, followup = [json.loads(c.args[0].content) for c in self.http.call_args_list]
        self.assertEqual(first["tool_choice"], "auto")
        self.assertEqual(followup["tool_choice"], "none")
        self.assertNotIn("tiles", first["messages"][-1]["content"])
        self.assertNotIn("HiddenName", str(followup))
        self.assertNotIn("test-key", str(followup))
        for hidden in ("seed", "rng", "strategy", "bankruptcies", "events"):
            self.assertNotIn(hidden, str(followup))
        schemas = [t["function"] for t in first["tools"]]
        self.assertEqual([s["name"] for s in schemas], self.strategy.last_diagnostic["tools_used"])
        self.assertTrue(all(s["description"] and not s["parameters"]["additionalProperties"] for s in schemas))
        replies = [m for m in followup["messages"] if m["role"] == "tool"]
        self.assertEqual([m["tool_call_id"] for m in replies], [f"call-{i}" for i in range(4)])
        roi, rival, deal, board = [json.loads(m["content"]) for m in replies]
        self.assertEqual(roi["builds"][0]["rent_gain"], 6)
        self.assertEqual(roi["builds"][0]["visits_to_break_even"], 9)
        self.assertEqual(roi["builds"][1]["gain_pct_per_visit"], 24)
        self.assertEqual(rival["worth"], game.worth(self.human))
        self.assertEqual(rival["districts"], [7])
        self.assertEqual(rival["mortgaged"], [5])
        self.assertEqual(deal["lot"], 14)
        self.assertEqual(deal["my_value_gain"], 10)
        self.assertEqual(deal["my_cash_after"], 150)
        self.assertTrue(deal["buyer_completes_set"])
        self.assertEqual(len(board["tiles"]), len(BOARD))
        self.assertEqual(board["players"][0]["pos"], 7)
        self.assertEqual(board["stock"]["houses"], 31)
        before = dict(zip(board["columns"], board["tiles"][3]))
        self.assertEqual((before["owner"], before["level"], before["rent"]), (1, 0, 8))
        self.assertEqual(game.levels[3], 1)
        self.assertIsNone(game.trade)
        self.assertEqual((self.strategy.requests_used, self.strategy.failed_requests), (2, 0))

    def test_trade_tool_checks_counter_without_changing_offer(self):
        self.human.cash = 90
        self.game.owners[1] = self.bot.id
        self.game.mortgaged[1] = True
        self.assertTrue(self.game.apply({"type": "offer", "price": 45, "lot": 1}))
        self.http.side_effect = [tools_response(("evaluate_trade", {"choice": 2, "price": 80})),
                                 response(choice=1)]
        self.assertEqual(bot_step(self.game), {"type": "reject"})
        payload = json.loads(self.http.call_args.args[0].content)
        deal = json.loads(payload["messages"][-1]["content"])
        self.assertEqual((deal["seller"], deal["buyer"], deal["interest"]), (1, 0, 3))
        self.assertEqual(deal["my_cash_after"], self.bot.cash + 80)
        self.assertEqual(deal["my_value_gain"], 50)
        self.assertEqual(self.game.owners[1], self.bot.id)

    def test_invalid_tool_calls_fail_locally_without_spending_another_request(self):
        self.game.active = self.bot.id
        self.game.owners[1], self.game.owners[3] = 0, 1
        for name, args in [("analyze_opponent", {"player_id": True}),
                           ("analyze_opponent", {"player_id": self.bot.id}),
                           ("get_board_state", {"seed": 1}), ("calculate_roi", {}),
                           ("evaluate_trade", {"choice": 0}), ("evaluate_trade", {"choice": 1, "price": 9999}),
                           ("evaluate_trade", {"choice": 1.0}), ("rent_risk", {})]:
            with self.subTest(name=name, args=args), self.assertLogs("monopoly.llm", "ERROR"):
                # Начинаем новый период планирования с той же позицией.
                self.game.round += 10
                self.http.return_value = tools_response((name, args))
                self.bot.choose_action(self.game)
                self.assertEqual(self.strategy.last_diagnostic["step"], "вызов инструмента")
                self.http.assert_called_once()
                self.http.reset_mock()

    def test_retry_after_empty_stop_cannot_trigger_third_request(self):
        self.start_groq_debt()
        self.http.side_effect = [stopped(), tools_response(("get_board_state", {}))]
        with self.assertLogs("monopoly.llm", "ERROR"):
            self.assertEqual(bot_step(self.game), {"type": "mortgage", "lot": 1})
        retry = json.loads(self.http.call_args.args[0].content)
        self.assertNotIn("tools", retry)
        self.assertEqual(self.http.call_count, 2)
        self.assertEqual(self.strategy.failed_requests, 2)

    def test_last_request_never_advertises_tools(self):
        os.environ["OPENROUTER_MAX_REQUESTS"] = "1"
        self.http.return_value = response(max_bid=0)
        self.auction()
        self.assertEqual(bot_step(self.game), {"type": "pass"})
        self.assertNotIn("tools", json.loads(self.http.call_args.args[0].content))
        self.http.assert_called_once()

    def auction(self):
        self.game.active = 0
        self.game.phase = "buy"
        self.human.pos = 11
        self.assertTrue(self.game.apply({"type": "auction"}))

    def test_ceiling_once_per_auction_including_zero(self):
        self.http.side_effect = [response(max_bid=3), response(max_bid=0)]
        self.auction()
        self.assertEqual(bot_step(self.game), {"type": "bid", "amount": 1})
        self.assertEqual(self.view()["lot"], 11)
        self.assertIn("3 $", self.strategy.last_diagnostic["decision"])
        self.assertTrue(self.game.apply({"type": "bid", "amount": 2}))
        self.assertEqual(bot_step(self.game), {"type": "bid", "amount": 3})
        self.assertTrue(self.game.apply({"type": "bid", "amount": 4}))
        self.assertEqual(bot_step(self.game), {"type": "pass"})
        self.http.assert_called_once()
        self.game.owners[11] = -1
        self.auction()
        self.assertEqual(bot_step(self.game), {"type": "pass"})
        self.assertEqual(self.strategy.requests_used, 2)

    def test_bad_bid_uses_local_bot_for_whole_auction(self):
        self.http.return_value = response(max_bid=self.bot.cash + 1)
        self.auction()
        with self.assertLogs("monopoly.llm", "ERROR"):
            self.assertEqual(bot_step(self.game)["type"], "bid")
        self.assertTrue(self.game.apply({"type": "bid", "amount": 10}))
        self.assertEqual(bot_step(self.game)["type"], "bid")
        self.http.assert_called_once()

    def test_model_proposes_buy_then_accepts_counter_without_repeated_offer(self):
        game = self.game
        game.active = self.bot.id
        game.owners[1], game.owners[3] = 0, 1
        self.http.side_effect = [response(choice=1, price=90), response(choice=0)]
        self.assertEqual(bot_step(game), {"type": "offer", "lot": 1, "price": 90})
        self.assertEqual(self.view()["options"]["1"]["type"], "offer")
        self.assertTrue(game.apply({"type": "counter", "price": 110}))
        self.assertEqual(bot_step(game), {"type": "accept"})
        self.assertEqual(self.view()["trade"]["buyer"], self.bot.id)
        self.assertEqual(game.owners[1], self.bot.id)
        self.assertEqual(self.http.call_count, 2)

    def test_offer_without_price_uses_visible_quote_and_keeps_reserve(self):
        game = self.game
        game.active, game.round = self.bot.id, 47
        game.owners[37], game.owners[39] = self.human.id, self.bot.id
        self.bot.cash = 75 + 185
        self.http.return_value = response(choice=1)
        self.assertEqual(bot_step(game), {"type": "offer", "lot": 37, "price": 185})
        offer = self.view()["options"]["1"]
        self.assertEqual(offer["price_range"], [1, 185])
        self.assertEqual(offer["default_price"], 185)
        self.assertTrue(game.apply({"type": "accept"}))
        self.assertEqual(self.bot.cash, 75)
        self.assertEqual(self.strategy.failed_requests, 0)
        self.http.assert_called_once()

    def test_offer_zero_price_uses_quote_after_mortgage_interest(self):
        game = self.game
        game.active, game.round = self.bot.id, 21
        game.owners[37], game.owners[39] = self.human.id, self.bot.id
        game.mortgaged[37] = True
        self.bot.cash = 75 + 162 + BOARD[37].interest
        self.http.return_value = response(choice=1, price=0)
        self.assertEqual(bot_step(game), {"type": "offer", "lot": 37, "price": 162})
        self.assertEqual(self.view()["options"]["1"]["price_range"], [1, 162])
        self.assertEqual(self.strategy.fallback_count, 0)
        self.http.assert_called_once()

    def test_sale_above_buyers_cash_uses_quote_from_same_option(self):
        game = self.game
        game.active, game.round = self.bot.id, 9
        game.owners[37], game.owners[39] = self.human.id, self.bot.id
        self.human.cash = 702
        self.http.return_value = response(choice=2, price=999)
        with self.assertLogs("monopoly.llm", "INFO") as logs:
            action = bot_step(game)
        sale = self.view()["options"]["2"]
        self.assertEqual(sale["price_range"], [1, 702])
        self.assertEqual(sale["default_price"], 600)
        self.assertEqual(action, {"type": "sell", "buyer": 0, "lot": 39, "price": 600})
        self.assertIn("цена из списка 600", " ".join(logs.output))
        self.assertEqual(self.strategy.failed_requests, 0)
        self.http.assert_called_once()

    def test_unaffordable_sale_is_not_auto_priced_below_equity(self):
        self.game.active = self.bot.id
        self.game.owners[1], self.game.owners[3] = 0, 1
        self.human.cash = 1
        self.http.return_value = response(choice=0)
        self.assertEqual(self.bot.choose_action(self.game), {"type": "roll"})
        self.assertNotIn("sell", [o["type"] for o in self.view()["options"].values()])

    def test_model_proposes_sale_and_skips_duplicate_after_rejection(self):
        game = self.game
        game.active = self.bot.id
        game.owners[1], game.owners[3] = 0, 1
        self.http.return_value = response(choice=2, price=250)
        self.assertEqual(bot_step(game), {"type": "sell", "buyer": 0, "lot": 3, "price": 250})
        self.assertTrue(game.apply({"type": "reject"}))
        self.assertEqual(self.bot.choose_action(game), {"type": "roll"})
        game.round += 1
        self.assertEqual(self.bot.choose_action(game), {"type": "roll"})
        self.http.assert_called_once()

    def test_reply_limits_price_by_buyers_cash_and_mortgage(self):
        self.human.cash = 90
        self.game.owners[1] = self.bot.id
        self.game.mortgaged[1] = True
        self.assertTrue(self.game.apply({"type": "offer", "price": 45, "lot": 1}))
        self.http.return_value = response(choice=2, price=80)
        self.assertEqual(bot_step(self.game), {"type": "counter", "price": 80})
        self.assertEqual(self.view()["options"]["2"]["price_range"], [46, 90 - BOARD[1].interest])

    def test_groq_reject_ignores_zero_price(self):
        os.environ.update(OPENROUTER_MODEL="openai/gpt-oss-20b", OPENROUTER_PROVIDER="groq")
        self.game.owners[1] = self.bot.id
        self.assertTrue(self.game.apply({"type": "offer", "lot": 1, "price": 70}))
        self.http.return_value = response(choice=1, price=0)
        self.assertEqual(bot_step(self.game), {"type": "reject"})
        payload = json.loads(self.http.call_args.args[0].content)
        self.assertNotIn("response_format", payload)
        self.assertIn("price_range", payload["messages"][0]["content"])
        self.assertEqual(self.strategy.failed_requests, 0)
        self.http.assert_called_once()

    def test_groq_build_in_trade_menu_ignores_spurious_price(self):
        os.environ.update(OPENROUTER_MODEL="openai/gpt-oss-20b", OPENROUTER_PROVIDER="Groq")
        game = self.game
        game.active, game.round = self.bot.id, 15
        game.owners[1] = game.owners[3] = game.owners[11] = self.bot.id
        game.owners[13] = self.human.id
        self.http.return_value = response(choice=1, price=999)
        cash = self.bot.cash
        self.assertEqual(bot_step(game), {"type": "build", "lot": 1})
        self.assertEqual(self.bot.cash, cash - BOARD[1].build)
        self.assertTrue(any("price_range" in item for item in self.view()["options"].values()))
        payload = json.loads(self.http.call_args.args[0].content)
        self.assertNotIn("response_format", payload)
        self.assertIn("price_range", payload["messages"][0]["content"])
        self.assertEqual(self.strategy.failed_requests, 0)
        self.assertEqual(self.strategy.fallback_count, 0)
        self.http.assert_called_once()

    def test_counter_still_requires_price(self):
        self.game.owners[1] = self.bot.id
        self.assertTrue(self.game.apply({"type": "offer", "lot": 1, "price": 70}))
        self.http.return_value = response(choice=2)
        with self.assertLogs("monopoly.llm", "ERROR"):
            self.assertEqual(bot_step(self.game), {"type": "counter", "price": 90})
        self.assertIn("Нужна целая цена", self.strategy.last_diagnostic["error"])
        self.assertEqual(self.strategy.failed_requests, 1)
        self.http.assert_called_once()

    def test_fractional_price_does_not_change_the_deal(self):
        self.game.owners[1] = self.bot.id
        self.assertTrue(self.game.apply({"type": "offer", "lot": 1, "price": 70}))
        self.http.return_value = response(choice=2, price=120.5)
        with self.assertLogs("monopoly.llm", "ERROR"):
            self.assertEqual(bot_step(self.game), {"type": "counter", "price": 90})
        self.assertIs(type(self.game.trade["price"]), int)
        self.assertIn("целым числом", self.strategy.last_diagnostic["error"])
        self.http.assert_called_once()

    def test_fractional_bid_is_not_used(self):
        self.http.return_value = response(max_bid=0.5)
        self.auction()
        with self.assertLogs("monopoly.llm", "ERROR"):
            self.assertEqual(bot_step(self.game), {"type": "bid", "amount": 1})
        self.assertIn("целым числом", self.strategy.last_diagnostic["error"])
        self.http.assert_called_once()

    def test_invalid_counter_falls_back_to_legal_price(self):
        self.human.cash = 55
        self.game.owners[1] = self.bot.id
        self.assertTrue(self.game.apply({"type": "offer", "price": 40, "lot": 1}))
        self.http.return_value = response(choice=2, price=56)
        with self.assertLogs("monopoly.llm", "ERROR"):
            self.assertEqual(bot_step(self.game), {"type": "counter", "price": 55})
        self.assertEqual(self.strategy.fallback_count, 1)

    def test_district_choice_and_local_followup(self):
        game = self.game
        game.active = self.bot.id
        for lot in (1, 3, 37, 39):
            game.owners[lot] = self.bot.id
        self.http.return_value = response(choice=1)
        self.assertEqual(bot_step(game), {"type": "build", "lot": 1})
        self.assertGreater(self.view()["options"]["1"]["next_rent"], game.rent(3))
        self.assertEqual(bot_step(game), {"type": "build", "lot": 3})
        self.http.assert_called_once()

    def start_groq_debt(self):
        os.environ.update(OPENROUTER_MODEL="openai/gpt-oss-20b", OPENROUTER_PROVIDER="groq")
        game = self.game
        game.active, game.round = self.bot.id, 30
        self.bot.cash = 0
        game.owners[1] = game.owners[3] = self.bot.id
        game._pay(self.bot, 50, reason="tax")
        game._advance()

    def test_groq_mortgage_choice_and_forced_liquidation(self):
        self.start_groq_debt()
        self.http.return_value = response(choice=1)
        self.assertEqual(bot_step(self.game), {"type": "mortgage", "lot": 3})
        view = self.view()
        self.assertEqual(view["shortfall"], 50)
        self.assertEqual(view["options"]["1"]["set_size"], 2)
        payload = json.loads(self.http.call_args.args[0].content)
        self.assertNotIn("response_format", payload)
        prompt = payload["messages"][0]["content"]
        self.assertIn("lost_rent", prompt)
        self.assertIn("proceeds", prompt)
        self.assertNotIn("price_range", prompt)
        self.assertEqual(self.strategy.failed_requests, 0)
        self.assertEqual(bot_step(self.game), {"type": "mortgage", "lot": 1})
        self.http.assert_called_once()

    def test_empty_stop_retries_once_without_replaying_private_output(self):
        self.start_groq_debt()
        self.http.side_effect = [stopped(), stopped('{"choice":1}', tokens=25)]
        with self.assertLogs("monopoly.llm", "INFO") as logs:
            self.assertEqual(bot_step(self.game), {"type": "mortgage", "lot": 3})
        first, retry = [json.loads(c.args[0].content) for c in self.http.call_args_list]
        self.assertEqual(first["messages"][1], retry["messages"][1])
        self.assertNotEqual(first["messages"][0], retry["messages"][0])
        self.assertNotIn("PRIVATE_MODEL_OUTPUT", str(retry) + str(logs.output))
        self.assertEqual(self.strategy.last_diagnostic["tokens"], 37)
        self.assertNotIn("error", self.strategy.last_diagnostic)
        self.assertEqual((self.strategy.requests_used, self.strategy.failed_requests), (2, 1))
        self.assertEqual(self.strategy.fallback_count, 0)

    def test_two_empty_stops_use_local_action_once(self):
        self.start_groq_debt()
        self.http.side_effect = [stopped(" \n"), stopped("")]
        with self.assertLogs("monopoly.llm", "ERROR"):
            self.assertEqual(bot_step(self.game), {"type": "mortgage", "lot": 1})
        self.assertEqual((self.strategy.requests_used, self.strategy.failed_requests), (2, 2))
        self.assertEqual(self.strategy.fallback_count, 1)
        self.assertEqual(self.http.call_count, 2)

    def test_empty_stop_never_exceeds_budget(self):
        self.start_groq_debt()
        os.environ["OPENROUTER_MAX_REQUESTS"] = "1"
        self.http.return_value = stopped()
        with self.assertLogs("monopoly.llm", "ERROR"):
            self.assertEqual(bot_step(self.game), {"type": "mortgage", "lot": 1})
        self.assertEqual((self.strategy.requests_used, self.strategy.failed_requests), (1, 1))
        self.http.assert_called_once()

    def test_text_parts_are_one_validated_command_without_retry(self):
        self.start_groq_debt()
        self.http.return_value = stopped([{"type": "text", "text": '{"choice":'}, {"type": "text", "text": '1}'}])
        self.assertEqual(bot_step(self.game), {"type": "mortgage", "lot": 3})
        self.assertEqual(self.strategy.failed_requests, 0)
        self.http.assert_called_once()

    def test_groq_parsing_error_is_explained_and_uses_local_bot_once(self):
        self.start_groq_debt()
        raw = {"error": {"message": "Parsing failed. The model generated output that could not be parsed.",
                         "failed_generation": "PRIVATE_MODEL_OUTPUT"}}
        problem = {"message": "Provider returned error", "metadata": {"raw": json.dumps(raw)}}
        self.http.return_value = httpx.Response(400, json={"error": problem})
        with self.assertLogs("monopoly.llm", "ERROR") as logs:
            self.assertEqual(bot_step(self.game), {"type": "mortgage", "lot": 1})
        self.assertIn("HTTP 400", self.strategy.last_diagnostic["error"])
        self.assertIn("разобрать ответ модели", self.strategy.last_diagnostic["error"])
        self.assertNotIn("PRIVATE_MODEL_OUTPUT", str(logs.output))
        self.assertEqual(self.strategy.failed_requests, 1)
        self.assertEqual(self.strategy.fallback_count, 1)
        self.http.assert_called_once()

    def test_mortgaged_trade_and_redemption(self):
        game = self.game
        game.owners[1] = 0
        game.mortgaged[1] = True
        self.assertTrue(game.apply({"type": "sell", "lot": 1, "buyer": 1, "price": 20}))
        self.http.side_effect = [response(choice=0), response(choice=1)]
        self.assertEqual(bot_step(game), {"type": "accept"})
        self.assertEqual(bot_step(game), {"type": "redeem", "lot": 1})
        self.assertFalse(game.mortgaged[1])
        self.assertEqual(self.view()["phase"], "transfer")

    def test_review_once_at_round_ten_keeps_local_instance_on_error_and_success(self):
        game = self.game
        game.active = self.bot.id
        game.owners[11] = 0
        local = self.strategy.fallback_bot
        self.http.side_effect = [response(reserve=140), TimeoutError()]
        for number in (9, 10, 10, 11):
            game.round = number
            self.assertEqual(self.bot.choose_action(game), {"type": "roll"})
        self.http.assert_called_once()
        self.assertEqual(self.view()["current_reserve"], 75)
        self.assertEqual(self.view()["players"][0]["max_rent"], game.rent(11))
        self.assertEqual(local.base_reserve, 140)
        self.assertIn("140 $", game.events[0]["text"])
        game.round = 20
        with self.assertLogs("monopoly.llm", "ERROR"):
            self.bot.choose_action(game)
        self.assertEqual(self.strategy.local_reserve, 140)
        self.assertIs(self.strategy.fallback_bot, local)
        self.assertIn("Тайм-аут", game.events[0]["text"])
        self.assertEqual(self.http.call_count, 2)

    def test_review_and_other_phases_share_budget(self):
        os.environ["OPENROUTER_MAX_REQUESTS"] = "1"
        self.http.return_value = response(reserve=0)
        self.game.active = self.bot.id
        self.game.round = 10
        self.game.owners[1] = self.game.owners[3] = self.bot.id
        self.assertEqual(bot_step(self.game)["type"], "build")
        self.assertEqual(self.strategy.local_reserve, 0)
        self.assertIn("лимит", self.strategy.last_diagnostic["skipped"])
        self.auction()
        self.assertEqual(bot_step(self.game)["type"], "bid")
        self.http.assert_called_once()
        self.assertEqual(self.strategy.fallback_count, 0)

    def test_model_cannot_override_selected_lot_or_inject_actions(self):
        self.game.active = self.bot.id
        self.game.owners[1] = self.game.owners[3] = self.bot.id
        self.http.side_effect = [response(choice=1, lot=39), response(choice=True), response(choice=-1)]
        for number in (1, 2, 3):
            self.game.round = number
            with self.assertLogs("monopoly.llm", "ERROR"):
                action = bot_step(self.game)
            self.assertIn(action["lot"], (1, 3))
        self.assertEqual(self.strategy.fallback_count, 3)
