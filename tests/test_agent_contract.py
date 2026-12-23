"""Сквозные сценарии: ход обычного бота, сеть заменена на HTTP-транспорт в памяти."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import httpx
from engine import BOARD, Game, Player
from bots.bots import BotConfig, bot_step
from bots.llm.tools import run, schemas
from bots.llm.state import snapshot, menu


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.dict(os.environ, {"OPENROUTER_API_KEY": "unittest-dummy"}, clear=True)
        )
        self.enterContext(
            patch("bots.llm.agent.ENV_FILE", Path(self.enterContext(TemporaryDirectory())) / ".env")
        )
        self.http = self.enterContext(patch.object(httpx.HTTPTransport, "handle_request"))
        self.payloads = []
        self.remaining = []

        def reply(request):
            payload = json.loads(request.content)
            self.payloads.append(payload)
            body = json.loads(payload["messages"][1]["content"])
            msg = self.remaining.pop(0)
            if isinstance(msg, httpx.Response):
                return msg
            if callable(msg):
                msg = msg(body)
            return httpx.Response(
                200,
                json={
                    "choices": [{"finish_reason": "stop", "message": {"role": "assistant", **msg}}]
                },
            )

        self.http.side_effect = reply

    def game(self, **params):
        self.bot = BotConfig("LLM", "llm", params).create(0, 42)
        self.s = self.bot.strategy
        self.g = Game([self.bot, Player(1, "Opponent")])
        return self.g

    def choice(self, k, **params):
        self.remaining.append(
            lambda data: {
                "content": json.dumps(
                    {"id": next(o["id"] for o in data["actions"] if o["action"] == k), **params}
                )
            }
        )

    def test_jail_is_model_strategy_and_forced_roll_is_local(self):
        g = self.game()
        g.actor.jail = 2
        g.actor.tokens.append("chance")
        self.choice("release")
        self.assertEqual(bot_step(g), {"type": "release"})
        self.assertEqual(bot_step(g), {"type": "roll"})
        self.assertEqual(
            (self.s.model_decisions, self.s.local_decisions, self.s.requests_used), (1, 1, 1)
        )

    def test_bid_ceiling_once_and_independent_reconsideration(self):
        for review in (False, True):
            g = self.game(reconsider_auctions=review)
            g.phase = "auction"
            g.auction = dict(lot=1, bid=0, leader=-1, next=0, dropped=[False, False])
            self.choice("limit", amount=6)
            self.assertEqual(self.s.choose_action(g), {"type": "bid", "amount": 1})
            g.auction["bid"] = 4
            self.assertEqual(self.s.choose_action(g), {"type": "bid", "amount": 5})
            g.auction["bid"] = 6
            if review:
                self.choice("limit", amount=10)
            self.assertEqual(self.s.choose_action(g)["type"], "bid" if review else "pass")
            g.auction["bid"] = 10
            self.assertEqual(self.s.choose_action(g), {"type": "pass"})
            self.assertEqual(self.s.requests_used, 1 + int(review))

    def test_optional_debt_and_transfer_are_independent(self):
        for llm in (True, False):
            g = self.game(llm_debt=llm)
            g.actor.cash = 10
            g.owners[1] = g.owners[3] = 0
            g.phase = "debt"
            g.debts = [dict(payer=0, recipient=1, amount=35, move_after=False, reason="долг")]
            if llm:
                self.choice("mortgage")
            self.assertEqual(bot_step(g)["type"], "mortgage")
            self.assertEqual(self.s.requests_used, int(llm))
            g = self.game(llm_redeem=llm)
            g.owners[1] = 0
            g.mortgaged[1] = True
            g.trade = {"lot": 1, "from": 0, "to": 1, "price": 90}
            g.phase = "transfer"
            if llm:
                self.choice("keep_mortgage")
            self.assertIn(bot_step(g)["type"], ("keep_mortgage", "redeem"))
            self.assertEqual(self.s.requests_used, int(llm))

    def test_malformed_price_falls_back_to_experienced(self):
        g = self.game(max_calls_per_decision=1)
        g.phase = "buy"
        g.actor.pos = 11
        self.remaining.append({"content": '{"id":true}'})
        self.assertEqual(bot_step(g), {"type": "buy"})
        self.assertEqual(
            (self.s.model_decisions, self.s.failed_requests, self.s.fallback_count), (0, 1, 1)
        )

    def test_tools_only_on_demand_and_last_request_forces_final(self):
        g = self.game(use_tools=True, max_calls_per_decision=2)
        g.phase = "buy"
        g.actor.pos = 5
        self.remaining.append(
            {
                "content": None,
                "tool_calls": [
                    dict(
                        id="r",
                        type="function",
                        function=dict(name="estimate_risk", arguments='{"cash":10}'),
                    )
                ],
            }
        )
        self.choice("auction")
        self.assertEqual(bot_step(g), {"type": "auction"})
        p, q = self.payloads
        self.assertEqual(q["tool_choice"], "none")
        self.assertNotIn("insufficient_out_of_36", str(p["messages"]))
        self.assertEqual(json.loads(q["messages"][-1]["content"])["insufficient_out_of_36"], 0)
        self.assertEqual(
            (self.s.tool_calls, self.s.model_decisions, self.s.requests_used), (1, 1, 2)
        )
        g = self.game(use_tools=False)
        g.phase = "buy"
        g.actor.pos = 5
        self.choice("buy")
        bot_step(g)
        self.assertNotIn("tools", self.payloads[-1])
        self.assertNotIn("insufficient_out_of_36", str(self.payloads[-1]))

    def test_unavailable_tool_is_not_executed_and_final_decision_recovers(self):
        g = self.game(use_tools=True)
        g.phase = "buy"
        g.actor.pos = 11
        self.remaining.append(
            {
                "content": None,
                "tool_calls": [
                    dict(
                        id="x", type="function", function=dict(name="calculate_roi", arguments="{}")
                    )
                ],
            }
        )
        self.choice("buy")
        self.assertEqual(bot_step(g)["type"], "buy")
        self.assertEqual(
            (self.s.fallback_count, self.s.tool_calls, self.s.requests_used), (0, 0, 2)
        )

    def test_tools_use_public_history_and_both_cash_balances(self):
        g = self.game()
        g.owners[1] = 1
        g.mortgaged[1] = True
        state = snapshot(g)
        options = menu(g)
        item = next(o for o in options if o["action"] == "offer" and o["lot"] == 1)
        result = run("evaluate_trade", dict(id=item["id"], price=125), state, options, [])
        self.assertEqual(result["buyer_cash_after_price"], g.actor.cash - 125)
        self.assertEqual(result["seller_cash_after_price"], g.players[1].cash + 125)
        self.assertEqual(result["mortgage_interest"], BOARD[1].interest)
        g.apply({"type": "offer", "price": 125, "lot": 1})
        g.apply({"type": "reject"})
        log = run("get_trade_history", {"player": 1}, snapshot(g), menu(g), g.trade_history)
        self.assertEqual([x["type"] for x in log], ["offer", "reject"])

    def rejected_offer(self, price, max_requests):
        g = self.game(max_requests=max_requests)
        g.owners[3] = 0
        g.owners[1] = 1
        self.choice("offer", price=price)
        self.assertEqual(bot_step(g), {"type": "offer", "lot": 1, "price": price})
        self.assertTrue(g.apply({"type": "reject"}))
        return g

    def test_fallback_skips_rejected_price_after_timeout(self):
        g = self.rejected_offer(price=60, max_requests=2)
        self.http.side_effect = httpx.ReadTimeout("timeout")
        self.assertEqual(bot_step(g)["type"], "roll")
        self.assertEqual((self.s.failed_requests, self.s.fallback_count), (1, 1))

    def test_fallback_skips_lower_price_after_budget_runs_out(self):
        g = self.rejected_offer(price=80, max_requests=1)
        self.assertEqual(bot_step(g)["type"], "roll")
        self.assertEqual((self.s.budget_exhaustions, self.http.call_count), (1, 1))

    def test_fallback_can_raise_a_rejected_offer(self):
        g = self.rejected_offer(price=59, max_requests=1)
        self.assertEqual(bot_step(g), {"type": "offer", "lot": 1, "price": 60})

    def test_no_budget_no_network(self):
        g = self.game(max_requests=0)
        g.phase = "buy"
        g.actor.pos = 11
        self.assertEqual(bot_step(g)["type"], "buy")
        self.assertEqual(
            (self.s.budget_exhaustions, self.s.fallback_count, self.http.call_count), (1, 1, 0)
        )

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
        self.assertEqual(
            (self.s.requests_used, self.s.failed_requests, self.s.fallback_count), (2, 1, 0)
        )
        g.phase = "buy"
        g.active = 0
        g.actor.pos = 13
        self.choice("buy")
        bot_step(g)
        self.assertIn("tools", self.payloads[-1])

    def test_groq_final_strict_keeps_requested_facts_without_tool_history(self):
        g = self.groq_game(use_tools=True)
        self.remaining.append(
            {
                "content": None,
                "tool_calls": [
                    dict(
                        id="r",
                        type="function",
                        function=dict(name="estimate_risk", arguments='{"cash":10}'),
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
        g = self.groq_game()
        self.remaining.append({"content": '```json\n{"id":0}\n```'})
        self.assertEqual(bot_step(g), {"type": "buy"})
        self.assertEqual(self.s.requests_used, 1)

    def test_double_invalid_reply_one_safe_retry_then_fallback(self):
        g = self.groq_game(max_calls_per_decision=4)
        self.remaining.extend([{"content": "not JSON DO_NOT_COPY"}, {"content": '{"id":999}'}])
        self.assertEqual(bot_step(g), {"type": "buy"})
        self.assertNotIn("DO_NOT_COPY", str(self.payloads[-1]))
        self.assertIn("идентификатора", self.s.last_diagnostic["error"])
        self.assertEqual(
            (self.s.requests_used, self.s.failed_requests, self.s.fallback_count), (2, 2, 1)
        )

    def test_unsupported_schema_retried_without_same_format(self):
        g = self.groq_game()
        self.remaining.append(
            httpx.Response(400, json={"error": {"message": "response_format unsupported"}})
        )
        self.choice("auction")
        self.assertEqual(bot_step(g)["type"], "auction")
        self.assertIn("response_format", self.payloads[0])
        self.assertNotIn("response_format", self.payloads[1])
        self.assertEqual(self.s.fallback_count, 0)

    def test_auth_failure_does_not_consume_retry(self):
        g = self.groq_game(use_tools=True)
        self.remaining.append(
            httpx.Response(401, json={"error": {"code": 401, "message": "invalid"}})
        )
        bot_step(g)
        self.assertEqual(
            (self.s.requests_used, self.s.failed_requests, self.s.fallback_count), (1, 1, 1)
        )

    def test_required_null_price_or_ambiguous_decision_not_accepted(self):
        from bots.llm.agent import _answer, _decision_schema
        from bots.llm.diagnostics import ModelError

        opts = [
            {"id": 0, "action": "roll"},
            {"id": 1, "action": "offer", "price": [10, 20], "lot": 1},
        ]
        schema = _decision_schema(opts)
        self.assertEqual(_answer('{"id":0,"price":null}', opts, schema), {"type": "roll"})
        for value in (
            '{"id":1,"price":null}',
            '{"id":1,"price":"11"}',
            '{"id":0,"id":1}',
            '{"id":0} {"id":1}',
        ):
            with self.assertRaises(ModelError):
                _answer(value, opts, schema)
