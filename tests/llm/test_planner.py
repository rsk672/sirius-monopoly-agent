"""Проверки двух запросов из одной позиции. Ответы OpenRouter заменяет AgentCase."""
import json
import os
from unittest.mock import patch

import httpx

from bots.bots import bot_step
from bots.llm import planner
from bots.llm.state import menu, snapshot
from tests.llm.agent_case import AgentCase


PLAN = dict(target="5+15+25+35", thesis="Получать доход со станций.",
            next_step="Предложить 240 за №5.", alternative="Собрать улицу 1+3.")
STYLE = "Сначала станции."


class PlannerTests(AgentCase):
    def position(self, **params):
        g = self.game(memory_mode="planner", style=STYLE, **params)
        self.s.settings.update(OPENROUTER_MODEL="google/gemma-4-26b-a4b-it",
                               OPENROUTER_PROVIDER="darkbloom/int4")
        g.owners[5] = g.owners[15] = 1
        return g

    def send(self, data=PLAN):
        self.remaining.append({"content": json.dumps(data)})

    def test_planner_sees_only_public_facts_and_executor_can_disagree(self):
        g = self.position()
        self.send()
        self.choice("offer", lot=15, price=260)
        self.assertEqual(bot_step(g), dict(type="offer", lot=15, price=260))
        plan_input, move = [json.loads(p["messages"][1]["content"]) for p in self.payloads]
        self.assertEqual(plan_input["style"], STYLE)
        self.assertNotIn("Opponent", str(plan_input))
        self.assertNotIn("seed", plan_input)
        self.assertEqual(plan_input["groups"][PLAN["target"]]["bank"], [25, 35])
        self.assertEqual(set(plan_input["buy_from_players"]), {"5", "15"})
        self.assertEqual(move["state"]["memory"]["proposal"], PLAN)
        self.assertEqual(self.s.memory.strategy.target, PLAN["target"])
        self.assertEqual(self.s.memory.strategy.alternative, PLAN["alternative"])
        report = self.decisions()[0]
        self.assertNotIn("target", report["memory"]["strategy"])
        self.assertEqual(report["planning"], PLAN)
        self.assertEqual(report["requests"], 2)

        self.assertTrue(g.apply(dict(type="reject")))
        self.choice("roll")
        self.assertEqual(bot_step(g), dict(type="roll"))
        self.assertEqual(len(self.payloads), 3)
        self.assertNotIn("planning", self.decisions()[-1])
        self.s.start_game(g, self.bot)
        self.assertIsNone(self.s.memory.strategy.target)
        self.assertIsNone(self.s.memory.strategy.alternative)

    def test_build_now_reflects_the_engine(self):
        g = self.position()
        g.owners[1] = g.owners[3] = 0
        g.owners[12] = g.owners[28] = 0
        state = snapshot(g)
        state["memory"] = self.s.memory.context(g, None)
        data = planner.brief(state, menu(g))
        self.assertEqual(set(data["build_now"]), {1, 3})
        self.assertEqual(data["groups"]["12+28"]["kind"], "utilities")
        self.assertEqual(data["groups"][PLAN["target"]]["kind"], "stations")

    def test_invalid_plan_does_not_replace_the_ordinary_decision(self):
        g = self.position()
        self.send(dict(PLAN, target="nonexistent"))
        self.choice("roll", target="capital", thesis="Сохранить капитал.")
        bot_step(g)
        self.assertEqual(self.s.memory.strategy.target, "capital")
        self.assertEqual(self.s.requests_used, 2)

    def test_small_budget_goes_to_the_move(self):
        g = self.position(max_requests=1)
        self.choice("roll")
        bot_step(g)
        self.assertEqual(self.s.requests_used, 1)
        self.assertNotIn("planning", self.decisions()[0])

    def test_last_slot_can_fix_an_illegal_command(self):
        g = self.position(max_calls_per_decision=3)
        self.send()
        self.choice("offer", lot=35, price=260)
        self.choice("roll")
        self.assertEqual(bot_step(g), dict(type="roll"))
        self.assertEqual(self.s.requests_used, 3)
        self.assertTrue(self.decisions()[0]["short_retry"])
        self.assertEqual(self.s.memory.strategy.target, PLAN["target"])

    def test_illegal_command_does_not_commit_a_plan(self):
        g = self.position(max_calls_per_decision=3)
        self.send()
        for _ in range(2):
            self.choice("offer", lot=35, price=260)
        with self.assertRaises(ValueError):
            bot_step(g)
        self.assertEqual(self.s.requests_used, 3)
        self.assertIsNone(self.s.memory.strategy.target)
        self.assertEqual(g.owners[35], -1)

    def test_seller_can_choose_any_outcome_even_if_buyer_completes_street(self):
        for kind, args in [("accept", {}), ("reject", {}), ("counter", {"price": 451})]:
            with self.subTest(kind=kind):
                g = self.position()
                g.owners[37], g.owners[39] = 0, 1
                g.active = 1
                self.assertTrue(g.apply(dict(type="offer", lot=37, price=350)))
                self.choice(kind, **args)
                self.assertEqual(bot_step(g), dict(type=kind, **args))
                messages = self.payloads[-1]["messages"]
                context = json.loads(messages[1]["content"])
                self.assertEqual(context["style"], STYLE)
                self.assertEqual(set(context["actions"]), {"reject", "accept", "counter"})
                self.assertNotIn("recent", context["state"]["memory"])
                self.assertIn("37, 39", messages[-1]["content"])
                self.assertIn(str(context["focus"]["accept"]["street_growth"]["rent_three_each"]["39"]),
                              messages[-1]["content"])
                self.assertEqual(self.s.requests_used, 1)
                if kind == "counter":
                    self.assertTrue(g.apply(dict(type="accept")))
                self.assertEqual(g.owners[37], 0 if kind == "reject" else 1)

    def test_new_target_after_completed_network_still_shows_legal_build(self):
        g = self.position()
        for lot in (1, 3, 5, 15, 25, 35):
            g.owners[lot] = 0
        self.s.memory.strategy.update(g, PLAN)
        g.round += 1
        self.send(dict(PLAN, target="1+3", next_step="Строить на №1."))
        self.choice("build", lot=1)
        self.assertEqual(bot_step(g), dict(type="build", lot=1))
        first, second = [json.loads(p["messages"][1]["content"]) for p in self.payloads]
        self.assertTrue(first["previous_active"])
        self.assertIn("№1", second["question"])
        self.assertEqual(self.s.memory.strategy.target, "1+3")
        self.assertEqual(g.levels[1], 1)

    def test_secret_in_a_plan_is_not_logged_or_forwarded(self):
        g = self.position()
        self.send(dict(PLAN, alternative="unittest-dummy"))
        self.choice("roll")
        bot_step(g)
        self.assertNotIn("unittest-dummy", str(self.payloads[1]))
        self.assertIsNone(self.decisions()[0]["planning"])

    @patch("bots.llm.llm_bot.sleep")
    def test_retry_uses_the_same_agent_and_the_same_state(self, pause):
        os.environ["LLM_DECISION_RETRIES"] = "2"
        g = self.position(max_requests=6, max_calls_per_decision=3)
        self.send()
        self.choice("offer", lot=35, price=260)
        self.choice("offer", lot=35, price=260)
        self.send(dict(PLAN, target="capital", thesis="Защитить отрыв."))
        self.choice("roll")
        self.assertEqual(bot_step(g), dict(type="roll"))
        self.assertEqual(self.payloads[0], self.payloads[3])
        self.assertEqual(self.s.memory.strategy.target, "capital")
        self.assertEqual((self.s.requests_used, self.s.model_decisions, self.s.fallback_count), (5, 1, 0))
        self.assertEqual(self.decisions()[0]["attempt"], 2)
        pause.assert_called_once_with(2)

    @patch("bots.llm.llm_bot.sleep")
    def test_retry_does_not_exceed_the_game_budget(self, pause):
        os.environ["LLM_DECISION_RETRIES"] = "2"
        g = self.position(max_requests=1)
        self.choice("offer", lot=35, price=260)
        with self.assertRaises(ValueError):
            bot_step(g)
        self.assertEqual(self.s.requests_used, 1)
        pause.assert_not_called()

    @patch("bots.llm.llm_bot.sleep")
    def test_payment_error_stops_but_502_can_retry(self, pause):
        os.environ["LLM_DECISION_RETRIES"] = "2"
        g = self.position(max_calls_per_decision=1)
        self.remaining.append(httpx.Response(402, json={"error": {"code": 402}}))
        with self.assertRaises(ValueError):
            bot_step(g)
        pause.assert_not_called()
        self.remaining.append(httpx.Response(502, json={"error": {"code": 502}}))
        self.choice("roll")
        self.assertEqual(bot_step(g), dict(type="roll"))
        self.assertEqual(self.s.requests_used, 3)
        pause.assert_called_once_with(2)

    @patch("bots.llm.llm_bot.sleep")
    def test_repeated_bad_reply_stops_after_two_extra_attempts(self, pause):
        os.environ["LLM_DECISION_RETRIES"] = "2"
        g = self.position(max_calls_per_decision=1)
        for _ in range(3):
            self.choice("offer", lot=35, price=260)
        with self.assertRaises(ValueError):
            bot_step(g)
        self.assertEqual((pause.call_count, self.s.requests_used), (2, 3))
        self.assertEqual(g.round, 1)
        self.assertEqual(g.phase, "roll")
