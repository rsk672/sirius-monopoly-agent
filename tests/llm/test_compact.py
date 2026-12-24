import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import httpx
from engine import Game, Player
from bots.bots import BotConfig, bot_step
from bots.llm import compact
from bots.llm.state import menu, snapshot


class AgentTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {
            "OPENROUTER_API_KEY": "unittest-dummy", "LLM_LOG_DIR": directory,
            "OPENROUTER_MODEL": "deepseek/deepseek-v4.1-flash-1214",
            "OPENROUTER_PROVIDER": "primalabs/mxfp4",
        }, clear=True))
        self.enterContext(
            patch("bots.llm.agent.ENV_FILE", Path(directory) / ".env")
        )
        self.http = self.enterContext(patch.object(httpx.HTTPTransport, "handle_request"))
        self.payloads = []
        self.remaining = []

        def reply(request):
            self.payloads.append(json.loads(request.content))
            reply = self.remaining.pop(0)
            if isinstance(reply, httpx.Response):
                return reply
            message = {"role": "assistant", **reply}
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": message}]})

        self.http.side_effect = reply

    def game(self, **params):
        bot = BotConfig("LLM", "llm", params).create(0, 42)
        self.s = bot.strategy
        return Game([bot, Player(1, "Opponent")])

    def choice(self, k, **params):
        self.remaining.append({"content": json.dumps(dict(action=k, **params))})

    def decisions(self):
        text = self.s.decision_log.path.read_text(encoding="utf-8")
        self.assertNotIn("unittest-dummy", text)
        return [json.loads(line) for line in text.splitlines()]

    def test_explicit_empty_style_does_not_inherit_the_strategy_text(self):
        g = self.game(style="")
        g.owners[5] = 1
        self.choice("roll")
        self.s.choose_action(g)
        self.assertNotIn(compact.DEFAULT_STYLE, self.payloads[0]["messages"][0]["content"])

    def test_temporary_rate_limit_retries_same_position(self):
        os.environ["LLM_DECISION_RETRIES"] = "2"
        g = self.game()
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
        g = self.game()
        g.owners[5] = 1
        self.remaining.append(httpx.Response(403, json={"error": {"code": 403}}))
        with self.assertRaisesRegex(ValueError, "403"):
            self.s.choose_action(g)
        self.assertEqual(self.s.requests_used, 1)
        self.assertEqual(self.s.model_decisions, 0)

    def test_portfolio_visibility_and_trade_freedom(self):
        g = self.game()
        g.owners[16] = g.owners[18] = 0
        g.owners[19] = 1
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
        g = self.game()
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

        g = self.game()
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

    def test_price_and_goal_come_from_model_in_one_call(self):
        g = self.game()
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
        g = self.game()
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
        g = self.game()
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
        g = self.game(use_tools=False, style="Коплю на дома")
        g.owners[5] = 1
        self.choice("roll", price=111, lot=5)
        self.assertEqual(self.s.choose_action(g), {"type": "roll"})
        system, user = self.payloads[0]["messages"]
        self.assertNotIn("Коплю на дома", system["content"])
        self.assertIn("Коплю на дома", user["content"])

    def test_rival_completion_visible_before_purchase_and_at_auction(self):
        g = self.game()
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

    def test_no_bid_before_the_ceiling_and_reset_on_new_auction(self):
        g = self.game()
        g.actor.cash = 187
        g.phase = "auction"
        g.auction = dict(lot=31, bid=0, leader=-1, next=0, dropped=[False, False])
        self.choice("limit", amount=37)
        for bid, expected in [(0, 10), (11, 21), (32, 37)]:
            g.auction["bid"] = bid
            self.assertEqual(self.s.choose_action(g), {"type": "bid", "amount": expected})
        g.auction["bid"] = 38
        self.assertEqual(self.s.choose_action(g), {"type": "pass"})
        self.assertEqual(self.s.requests_used, 1)
        g.auction = dict(lot=1, bid=29, leader=1, next=0, dropped=[False, False])
        self.choice("pass")
        self.assertEqual(self.s.choose_action(g), {"type": "pass"})
        self.assertEqual(self.s.requests_used, 2)

    def test_no_budget_no_network(self):
        g = self.game(max_requests=0)
        g.phase = "buy"
        g.actor.pos = 11
        with self.assertRaisesRegex(ValueError, "бюджет"):
            bot_step(g)
        self.assertEqual(
            (self.s.budget_exhaustions, self.s.fallback_count, self.http.call_count), (1, 0, 0)
        )

    def test_invalid_moves_stop_without_substituting_a_bot(self):
        game = self.game(max_calls_per_decision=2)
        game.owners[5] = 1
        self.choice("offer", lot=5, price=-3)
        self.choice("offer@5", price=-3)
        with self.assertRaisesRegex(ValueError, "Ход не сделан"):
            bot_step(game)
        self.assertIsNone(game.trade)
        self.assertEqual((self.s.requests_used, self.s.model_decisions), (2, 0))

    def test_only_planner_asks_for_a_target(self):
        for mode in ("planner", "adaptive", "off"):
            game = self.game(memory_mode=mode)
            game.owners[5] = 1
            self.choice("roll")
            self.s.choose_action(game)
            schema = self.payloads[-1]["response_format"]["json_schema"]["schema"]
            self.assertEqual("target" in schema["required"], mode == "planner")
            self.assertEqual(bool(self.s.memory.context(game, None)), mode != "off")
