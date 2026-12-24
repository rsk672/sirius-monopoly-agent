import json
import os
from unittest.mock import patch
import httpx
from engine import BOARD
from bots.bots import bot_step
from .agent_case import AgentCase


class ResponseTests(AgentCase):
    def groq_game(self, **kw):
        os.environ.update(OPENROUTER_PROVIDER="Groq", OPENROUTER_MODEL="openai/gpt-oss-20b")
        g = self.game(**kw)
        g.phase = "buy"
        g.actor.pos = 11
        return g

    def test_supplier_tool_400_recovers_only_this_decision(self):
        g = self.groq_game(use_tools=True, max_requests=4)
        self.remaining.append(
            httpx.Response(
                400,
                json={
                    "error": {
                        "code": 400,
                        "message": "Provider returned error",
                        "metadata": {
                            "raw": json.dumps(
                                {
                                    "error": {
                                        "code": "tool_use_failed",
                                        "message": "attempted to call tool 'json'",
                                        "failed_generation": "NOT_FOR_HISTORY",
                                    }
                                }
                            )
                        },
                    }
                },
            )
        )
        self.choice("buy")
        bot_step(g)
        p, q = self.payloads
        self.assertIn("tools", p)
        self.assertNotIn("response_format", p)
        self.assertNotIn("tools", q)
        self.assertNotIn("tool_choice", q)
        self.assertTrue(q["response_format"]["json_schema"]["strict"])
        self.assertNotIn("NOT_FOR_HISTORY", str(q))
        row, = self.decisions()
        self.assertEqual(row["requests"], 2)
        self.assertEqual(row["tool_calls"], [])
        self.assertIn("repair_reason", row)
        self.assertFalse(row["fallback"])
        self.assertEqual(
            (self.s.requests_used, self.s.failed_requests, self.s.fallback_count), (2, 1, 0)
        )
        g.phase = "buy"
        g.active = 0
        g.actor.pos = 13
        self.choice("buy")
        bot_step(g)
        self.assertIn("tools", self.payloads[-1])

    def test_truncated_first_call_uses_remaining_slot_for_command_only(self):
        os.environ.update(OPENROUTER_PROVIDER="mistral/zdr", OPENROUTER_MODEL="mistralai/mistral-5-nano")
        g = self.game(use_tools=True, max_requests=2, max_calls_per_decision=2)
        g.phase = "buy"
        g.actor.pos = 11
        self.remaining.append(httpx.Response(200, json={
            "choices": [{"finish_reason": "length", "message": {"content": ""}}],
            "usage": {"total_tokens": 2200, "completion_tokens": 2048,
                      "completion_tokens_details": {"reasoning_tokens": 2047}},
        }))
        self.choice("buy")
        self.assertEqual(bot_step(g), {"type": "buy"})
        first, second = self.payloads
        self.assertIn("tools", first)
        self.assertNotIn("tools", second)
        self.assertTrue(second["response_format"]["json_schema"]["strict"])
        row, = self.decisions()
        self.assertEqual((row["token_limit"], row["reasoning_tokens"]), (2048, 2047))
        self.assertEqual((row["source"], row["requests"]), ("llm", 2))
        self.assertEqual(self.s.fallback_count, 0)

    def test_nano_retries_truncated_final_only_with_explicit_budget(self):
        g = self.game(max_requests=3, max_calls_per_decision=3, use_tools=True)
        g.owners[11] = 1
        self.remaining.append({"tool_calls": [
            dict(id="market", type="function", function=dict(name="analyze_market", arguments='{"lot":11}'))
        ]})
        self.remaining.append(httpx.Response(200, json={
            "choices": [{"finish_reason": "length", "message": {"content": ""}}],
            "usage": {"completion_tokens": 2048},
        }))
        self.choice("offer", lot=11, price=183)
        self.assertEqual(bot_step(g), dict(type="offer", lot=11, price=183))
        self.assertEqual(self.s.requests_used, 3)
        self.assertTrue(self.s.last_diagnostic["short_retry"])
        self.assertNotIn("tools", self.payloads[1])
        self.assertNotIn("tools", self.payloads[2])
        self.assertEqual(g.owners[11], 1)
        self.assertEqual(g.trade_count, 1)
        self.assertEqual(g.trade["price"], 183)

    def test_nano_compares_multiple_prices_using_one_round_trip(self):
        g = self.game(max_requests=3, use_tools=True)
        g.owners[5] = 1
        self.remaining.append({"tool_calls": [
            dict(id=str(p), type="function", function=dict(name="evaluate_trade",
                arguments=json.dumps(dict(lot=5, price=p)))) for p in (185, 240, 280)
        ]})
        self.choice("offer", lot=5, price=251)
        self.assertEqual(bot_step(g), dict(type="offer", lot=5, price=251))
        first, final = self.payloads
        packed = json.loads(final["messages"][-2]["content"])["tool_results"]
        rows = [packed["common_result"] | variant["result"] for variant in packed["variants"]]
        self.assertEqual(rows, [r["result"] for r in self.decisions()[0]["tool_calls"]])
        self.assertEqual((self.s.tool_calls, self.s.requests_used), (3, 2))
        self.assertNotIn("tools", final)

    def test_nano_uses_strict_schema_for_final_answer(self):
        os.environ.update(OPENROUTER_PROVIDER="mistral/zdr", OPENROUTER_MODEL="mistralai/mistral-5-nano")
        g = self.game(use_tools=False)
        g.phase = "buy"
        g.actor.pos = 11
        self.choice("buy")
        self.assertEqual(bot_step(g), {"type": "buy"})
        self.assertTrue(self.payloads[0]["response_format"]["json_schema"]["strict"])
        self.assertEqual(self.s.fallback_count, 0)

    def test_groq_final_strict_keeps_requested_facts_without_tool_history(self):
        g = self.groq_game(use_tools=True)
        self.remaining.append(
            {
                "content": None,
                "tool_calls": [
                    dict(
                        id="r",
                        type="function",
                        function=dict(name="evaluate_purchase", arguments=json.dumps({"price": BOARD[g.actor.pos].price})),
                    )
                ],
            }
        )
        self.choice("buy")
        bot_step(g)
        final = self.payloads[-1]
        self.assertNotIn("tools", final)
        self.assertEqual(final["response_format"]["type"], "json_schema")
        self.assertTrue(all(m["role"] in ("user", "system") for m in final["messages"]))
        self.assertIn("insufficient_out_of_36", str(final["messages"]))
        self.assertEqual(
            (self.s.tool_calls, self.s.failed_requests, self.s.requests_used), (1, 0, 2)
        )

    def test_fenced_answer_works_on_first_attempt(self):
        g = self.groq_game(use_tools=False, memory_mode="off")
        self.remaining.append({"content": '```json\n{"action":"buy"}\n```'})
        self.assertEqual(bot_step(g), {"type": "buy"})
        self.assertEqual(self.s.requests_used, 1)

    def test_double_invalid_reply_one_safe_retry_then_error(self):
        g = self.groq_game(max_calls_per_decision=4)
        self.remaining.extend([{"content": "not JSON DO_NOT_COPY"}, {"content": '{"id":999}'}])
        with self.assertRaisesRegex(ValueError, "Ход не сделан"):
            bot_step(g)
        self.assertNotIn("DO_NOT_COPY", str(self.payloads[-1]))
        self.assertIn("тип действия", self.s.last_diagnostic["error"])
        self.assertEqual(
            (self.s.requests_used, self.s.failed_requests, self.s.fallback_count), (2, 2, 0)
        )

    def test_unsupported_schema_retried_without_same_format(self):
        g = self.groq_game(use_tools=False, memory_mode="off")
        self.remaining.append(
            httpx.Response(400, json={"error": {"message": "response_format unsupported"}})
        )
        self.choice("auction")
        self.assertEqual(bot_step(g)["type"], "auction")
        self.assertIn("response_format", self.payloads[0])
        self.assertNotIn("response_format", self.payloads[1])
        self.assertEqual(self.s.fallback_count, 0)

    def test_published_explanation_and_tool_are_linked_to_their_requests(self):
        os.environ["OPENROUTER_REASONING"] = "true"
        os.environ["OPENROUTER_REASONING_EFFORT"] = "high"
        g = self.game(use_tools=True)
        g.owners[31] = 0
        self.remaining.append(dict(reasoning="NOT_FOR_HISTORY", reasoning_details=[
            dict(type="reasoning.text", text="NOT_FOR_HISTORY"),
            dict(type="reasoning.encrypted", data="NOT_FOR_HISTORY"),
            dict(type="reasoning.summary", summary="Сравнение покупателей. unittest-dummy")],
            tool_calls=[dict(id="t", type="function", function=dict(
                name="evaluate_trade", arguments='{"lot":31,"price":300}'))]))
        self.choice("roll", goal="Сохранить участок", why="Нет прибавки к капиталу. unittest-dummy")
        self.assertEqual(self.s.choose_action(g), {"type":"roll"})
        row, = self.decisions()
        self.assertEqual(row["explanation"]["goal"], "Сохранить участок")
        self.assertIn("[REDACTED]", row["explanation"]["why"])
        self.assertFalse(self.payloads[0]["reasoning"]["exclude"])
        self.assertEqual(self.payloads[0]["reasoning"]["effort"], "high")
        self.assertEqual(row["calls"][0]["effort"], "high")
        self.assertEqual(row["calls"][0]["provider_summary"], "Сравнение покупателей. [REDACTED]")
        self.assertIsNone(row["calls"][1]["provider_summary"])
        self.assertEqual(row["tool_calls"][0]["request"], 1)
        self.assertNotIn("why", row.get("note", {}))
        self.assertIn("sell", row["context"]["actions"])

    def test_unknown_reasoning_effort_does_not_send_a_request(self):
        os.environ["OPENROUTER_REASONING_EFFORT"] = "typo"
        g = self.groq_game(use_tools=False)
        with self.assertRaisesRegex(ValueError, "OPENROUTER_REASONING_EFFORT"):
            self.s.choose_action(g)
        self.assertEqual(self.payloads, [])

    def test_diagnostics_off_and_failed_attempt(self):
        os.environ["LLM_EXPLAIN"] = "false"
        g = self.groq_game(use_tools=False, memory_mode="off", max_requests=1)
        self.remaining.append({"content":"NOT_FOR_HISTORY"})
        with self.assertRaises(ValueError):
            self.s.choose_action(g)
        self.assertTrue(self.payloads[0]["reasoning"]["exclude"])
        self.assertNotIn("goal", self.payloads[0]["response_format"]["json_schema"]["schema"]["properties"])
        failed = self.s.decision_log.path.with_name("failed_decisions.jsonl").read_text()
        self.assertNotIn("NOT_FOR_HISTORY", failed)
        self.assertEqual(json.loads(failed)["status"], "failed")
        self.assertIsNone(json.loads(failed)["action"])

    def test_trade_tool_then_final_command_under_two_requests(self):
        g = self.game(use_tools=True, max_requests=2)
        g.owners[11] = 1
        g.active = 1
        self.assertTrue(g.apply(dict(type="sell", lot=11, buyer=0, price=1140)))
        self.remaining.append({"tool_calls": [
            dict(id="trade", type="function", function=dict(name="evaluate_trade",
                                                            arguments='{"price":1140}'))
        ]})
        self.choice("reject")
        self.assertEqual(bot_step(g), {"type": "reject"})
        first, final = self.payloads
        self.assertEqual([t["function"]["name"] for t in first["tools"]], ["evaluate_trade", "analyze_market"])
        self.assertNotIn("tools", final)
        facts = json.loads(final["messages"][-2]["content"])["tool_results"][0]["result"]
        self.assertEqual(facts["buyer_capital_delta"], -1000)
        self.assertEqual(self.s.last_diagnostic["tools_used"], ["evaluate_trade"])
        self.assertEqual((self.s.requests_used, self.s.fallback_count), (2, 0))

    @patch("bots.llm.agent.sleep")
    def test_rate_limit_within_budget_retries_same_position(self, sleep):
        g = self.game(max_requests=2, use_tools=True)
        g.phase, g.actor.pos = "buy", 11
        self.remaining.append(httpx.Response(429, headers={"Retry-After": "2"}, json={"error": {"code": 429}}))
        self.choice("buy")
        self.assertEqual(bot_step(g), {"type": "buy"})
        sleep.assert_called_once_with(2)
        self.assertEqual((self.s.requests_used, self.s.model_decisions, self.s.fallback_count), (2,1,0))
        self.assertEqual(self.payloads[0]["messages"][1], self.payloads[1]["messages"][1])

    @patch("bots.llm.agent.sleep")
    def test_rate_limit_never_extends_budget(self, sleep):
        g = self.game(max_requests=1)
        g.phase, g.actor.pos = "buy", 11
        self.remaining.append(httpx.Response(429, json={"error": {"code": 429}}))
        with self.assertRaisesRegex(ValueError, "429"):
            bot_step(g)
        sleep.assert_not_called()
        self.assertEqual(self.s.requests_used, 1)
        self.assertEqual(g.owners[11], -1)

    def test_auth_failure_does_not_consume_retry(self):
        g = self.groq_game(use_tools=True)
        self.remaining.append(
            httpx.Response(401, json={"error": {"code": 401, "message": "invalid"}})
        )
        with self.assertRaisesRegex(ValueError, "401"):
            bot_step(g)
        self.assertEqual(
            (self.s.requests_used, self.s.failed_requests, self.s.fallback_count), (1, 1, 0)
        )

    def test_required_null_price_or_ambiguous_decision_not_accepted(self):
        from bots.llm.agent import _answer, _decision_schema
        from bots.llm.diagnostics import ModelError

        opts = {"roll": {}, "offer": {"price_by_lot": {1: [10, 20]}}}
        schema = _decision_schema(opts)
        reply = '{"action":"roll","price":null,"lot":null}'
        self.assertEqual(_answer(reply, opts, schema), {"type": "roll"})
        for value in (
            '{"action":"offer","lot":1,"price":null}',
            '{"action":"offer","lot":1,"price":"11"}',
            '{"action":"roll","action":"offer"}',
            '{"action":"roll"} {"action":"roll"}',
            '{"id":0}',
        ):
            with self.assertRaises(ModelError):
                _answer(value, opts, schema)
