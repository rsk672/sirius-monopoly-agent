"""Бесплатные проверки. Сеть перехватывается в AgentCase."""

import json
import os
from unittest.mock import patch

import httpx
from bots.llm import compact
from bots.llm.llm_bot import LLMBot
from bots.llm.state import menu, snapshot

from .agent_case import AgentCase


class CompactTests(AgentCase):
    def setUp(self):
        super().setUp()
        os.environ.update(
            OPENROUTER_PROVIDER="primalabs/mxfp4",
            OPENROUTER_MODEL="deepseek/deepseek-v4.1-flash-1214",
        )

        def reply(request):
            self.payloads.append(json.loads(request.content))
            reply = self.remaining.pop(0)
            if isinstance(reply, httpx.Response):
                return reply
            message = {"role": "assistant", **reply}
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": message}]})

        self.http.side_effect = reply

    def start(self, **kwargs):
        return self.game(
            compact_policy="campaign", memory_mode="planner", max_calls_per_decision=3, **kwargs
        )

    def test_explicit_mode(self):
        self.assertNotIn("COMPACT_POLICY", LLMBot().settings)
        for key in compact.STYLES:
            self.assertEqual(LLMBot(compact_policy=key).settings["COMPACT_POLICY"], key)
        with self.assertRaises(ValueError):
            LLMBot(compact_policy="bad")

    def test_web_game_inherits_policy_without_exposing_the_key(self):
        from play import handle_api, sessions

        os.environ["LLM_COMPACT_POLICY"] = "campaign"
        initial = handle_api(
            "/api/new", {"bots": ["llm"], "seed": 42, "llm_options": [{"memory_mode": "strategy"}]}
        )
        ident = initial["game_id"]
        self.addCleanup(sessions.pop, ident)
        game = sessions[ident].game
        self.assertEqual(game.players[1].strategy.settings["COMPACT_POLICY"], "campaign")
        self.http.assert_not_called()
        game.active, game.phase = 1, "buy"
        game.actor.pos = 11
        self.choice("buy", why="Нет других владельцев")
        request = {"game_id": ident, "version": 0}
        result = handle_api("/api/advance", request)
        self.assertEqual(game.owners[11], 1)
        self.assertEqual(handle_api("/api/advance", request), result)
        self.assertEqual(len(self.payloads), 1)
        self.assertNotIn("unittest-dummy", json.dumps(result))
        self.assertNotIn("why", result["llm"])

    def test_explicit_empty_style_does_not_inherit_the_strategy_text(self):
        g = self.start(style="")
        g.owners[5] = 1
        self.choice("roll")
        self.s.choose_action(g)
        self.assertNotIn(compact.STYLES["campaign"], self.payloads[0]["messages"][0]["content"])

    def test_policy_from_bot_has_priority_over_environment(self):
        os.environ["LLM_COMPACT_POLICY"] = "campaign"
        self.assertEqual(LLMBot(compact_policy="builder").settings["COMPACT_POLICY"], "builder")

    def test_temporary_rate_limit_retries_same_position(self):
        os.environ["LLM_DECISION_RETRIES"] = "2"
        g = self.start()
        g.owners[5] = 1
        self.remaining.append(
            httpx.Response(429, headers={"retry-after": "4"}, json={"error": {"code": 429}})
        )
        self.choice("roll")
        with patch("bots.llm.llm_bot.sleep") as wait:
            self.assertEqual(self.s.choose_action(g), {"type": "roll"})
        wait.assert_called_once_with(4)
        self.assertEqual(self.s.requests_used, 2)
        self.assertEqual(self.s.model_decisions, 1)
        self.assertEqual(self.payloads[0]["messages"], self.payloads[1]["messages"])

    def test_denied_key_is_not_retried(self):
        os.environ["LLM_DECISION_RETRIES"] = "2"
        g = self.start()
        g.owners[5] = 1
        self.remaining.append(httpx.Response(403, json={"error": {"code": 403}}))
        with self.assertRaisesRegex(ValueError, "403"):
            self.s.choose_action(g)
        self.assertEqual(self.s.requests_used, 1)
        self.assertEqual(self.s.model_decisions, 0)

    def test_portfolio_visibility_and_trade_freedom(self):
        g = self.game(compact_policy="portfolio", memory_mode="planner")
        g.owners[16] = g.owners[18] = 0
        g.owners[19] = 1
        # Прежние отказы — информация, не основание запретить новую цену.
        self.choice("offer", lot=19, price=274, target="16+18+19", why="Изменилась ситуация")
        self.assertEqual(self.s.choose_action(g), {"type": "offer", "lot": 19, "price": 274})
        view = self.payloads[0]["messages"][1]["content"]
        self.assertIn("мне нужен №19", view)
        self.assertIn("наличными", view)
        self.assertNotIn("Opponent", view)
        self.assertNotIn("seed", view)
        self.assertNotIn("бот", view)
        self.assertEqual(self.s.memory.strategy.target, "16+18+19")

    def test_counter_has_no_second_confirmation_for_seller(self):
        g = self.game(compact_policy="receipt", memory_mode="planner")
        g.active = 1
        g.owners[37], g.owners[39] = 1, 0
        self.assertTrue(g.apply(dict(type="offer", lot=39, price=400)))
        self.choice("counter", price=500)
        self.assertTrue(g.apply(self.s.choose_action(g)))
        view = self.payloads[0]["messages"][1]["content"]
        self.assertIn("P0 владеет №39", view)
        self.assertIn("P1 получает №39", view)
        self.assertIn("второго подтверждения нет", view)
        self.assertIn("у P1 вся улица", view)
        self.assertTrue(g.apply(dict(type="accept")))
        self.assertEqual(g.owners[39], 1)

    def test_receipt_shows_paid_price_only_after_accept(self):
        from bots.llm.portfolio import receipts

        g = self.game(compact_policy="receipt", memory_mode="strategy")
        g.owners[31] = 1
        self.assertTrue(g.apply(dict(type="offer", lot=31, price=300)))
        self.assertTrue(g.apply(dict(type="counter", price=345)))
        self.choice("accept")
        self.assertTrue(g.apply(self.s.choose_action(g)))
        self.assertNotIn("Сделка закрыта", self.payloads[0]["messages"][1]["content"])
        self.choice("roll")
        self.s.choose_action(g)
        view = self.payloads[1]["messages"][1]["content"]
        self.assertIn("P1 продал №31 игроку P0 за 345", view)
        self.assertIn("sell начинает новую продажу", view)
        self.assertNotIn("Сделка закрыта", receipts(snapshot(g), menu(g), g.trade_history))

    def test_refusals_do_not_expose_opponent_internals(self):
        from bots.llm.portfolio import refusals

        memory = {
            "opponents": {
                1: {
                    "last_plot": {"accept": 1, "reject": 7, "counter": 0},
                    "name": "HIDDEN",
                    "reserve": 9999,
                }
            },
            "declined": [{"my_action": "offer", "lot": 5, "price": 300, "times": 2}],
        }
        text = refusals({"memory": memory})
        self.assertIn("[1, 7, 0]", text)
        self.assertIn("5:300×2", text)
        self.assertNotIn("9999", text)
        self.assertNotIn("HIDDEN", text)

    def test_price_and_goal_come_from_model_in_one_call(self):
        g = self.start()
        g.owners[5] = 1
        self.choice("offer", lot=5, price=227, buyer=0, target="5+15+25+35", why="Собираю сеть")
        self.assertEqual(self.s.choose_action(g), {"type": "offer", "lot": 5, "price": 227})
        self.assertEqual(self.s.memory.strategy.target, "5+15+25+35")
        self.assertEqual(len(self.payloads), 1)
        p = self.payloads[0]
        self.assertFalse(p["provider"]["allow_fallbacks"])
        self.assertEqual(p["provider"]["max_price"]["prompt"], 0.034)
        self.assertNotIn("unittest-dummy", str(p["messages"]))
        self.assertEqual(self.s.fallback_count, 0)
        self.assertEqual(self.decisions()[0]["explanation"]["why"], "Собираю сеть")

    def test_wrong_lot_is_repaired_by_model(self):
        g = self.start()
        g.owners[5], g.owners[15] = 1, 0
        self.choice("offer", lot=15, price=200)
        self.choice("offer@5", price=234)
        self.assertEqual(self.s.choose_action(g), {"type": "offer", "lot": 5, "price": 234})
        schema = self.payloads[-1]["response_format"]["json_schema"]["schema"]
        choices = schema["properties"]["action"]["enum"]
        self.assertIn("roll", choices)
        self.assertIn("offer@5", choices)
        self.assertNotIn("offer@15", choices)
        self.assertNotIn("lot", schema["required"])

    def test_tool_result_goes_back_to_model(self):
        g = self.start()
        g.actor.pos = 5
        g.phase = "buy"
        self.choice("evaluate_purchase", price=200)
        self.choice("buy", why="Доход от ренты")
        self.assertEqual(self.s.choose_action(g), {"type": "buy"})
        self.assertEqual(self.s.tool_calls, 1)
        self.assertEqual(len(self.payloads), 2)
        result = self.decisions()[0]["tool_calls"][0]
        self.assertIn(compact.brief(result["result"]), self.payloads[1]["messages"][-1]["content"])

    def test_option_to_refuse_and_user_style(self):
        g = self.start(use_tools=False, style="Коплю на дома")
        g.owners[5] = 1
        self.choice("roll", price=111, lot=5)
        self.assertEqual(self.s.choose_action(g), {"type": "roll"})
        system, user = self.payloads[0]["messages"]
        self.assertNotIn("Коплю на дома", system["content"])
        self.assertIn("Коплю на дома", user["content"])

    def test_last_lot_warning_does_not_remove_sale(self):
        g = self.start()
        g.owners[16] = g.owners[19] = 1
        g.owners[18] = 0
        state = snapshot(g)
        options = menu(g)
        self.assertIn(18, options["sell"]["max_price_by_lot_then_buyer"])
        self.assertIn("[18,1]", compact.position(state, options, race=True))
        self.assertIsNotNone(compact.street_info(state, 18, 1, 100))
        self.assertIsNone(compact.street_info(state, 5, 1, 100))

    def test_negotiation_context_uses_public_rent_and_own_bids(self):
        g = self.start()
        g.actor.pos = 39
        g.owners[5] = 1
        g.owners[15] = 1
        s = snapshot(g)
        s["memory"] = {
            "declined": [
                {"my_action": "offer", "lot": 5, "price": 252, "times": 2},
                {"my_action": "sell", "lot": 1, "price": 145, "times": 1},
            ]
        }
        text = compact.negotiation_context(s, menu(g))
        self.assertIn("5/252/2", text)
        self.assertNotIn("1/145/1", text)
        self.assertIn('"5":50', text)
        self.assertNotIn('"15":50', text)

    def test_rival_completion_visible_before_purchase_and_at_auction(self):
        g = self.start()
        g.actor.pos = 19
        g.actor.cash = 176
        g.owners[16] = g.owners[18] = 1
        g.owners[5] = 0
        g.phase = "buy"
        s = snapshot(g)
        text = compact.lot_context(s, menu(g))
        self.assertIn("не хватает 24", text)
        self.assertIn("Залог доступен", text)
        self.assertIn("игроку 1 полную улицу", text)
        s.update(phase="auction", auction={"lot": 19, "bid": 2})
        s["players"][0]["pos"] = 0
        at_auction = compact.lot_context(s, {"pass": {}, "limit": {"amount": [3, 176]}})
        self.assertIn("игроку 1 полную улицу", at_auction)
        self.assertNotIn("Залог доступен", at_auction)
        s["owners"][16] = -1
        self.assertNotIn("полную улицу", compact.lot_context(s, {}))
