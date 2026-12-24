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
from bots.llm.prompts import SYSTEM_PROMPT
from bots.llm.state import snapshot, menu


class ContractTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {
            "OPENROUTER_API_KEY": "unittest-dummy", "LLM_LOG_DIR": directory,
        }, clear=True))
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
        self.remaining.append({"content": json.dumps(dict(action=k, **params))})

    def decisions(self):
        text = self.s.decision_log.path.read_text(encoding="utf-8")
        self.assertNotIn("unittest-dummy", text)
        self.assertNotIn("NOT_FOR_HISTORY", text)
        return [json.loads(line) for line in text.splitlines()]

    def test_sale_guard_catches_79_for_300_without_another_request(self):
        g = self.game(use_tools=True)
        g.owners[31] = 0
        g.actor.cash, g.players[1].cash = 79, 481
        self.choice("sell", lot=31, buyer=1, price=79)
        self.assertEqual(self.s.choose_action(g), {"type": "roll"})
        row, = self.decisions()
        self.assertEqual(row["model_action"]["price"], 79)
        self.assertEqual(row["sale_check"], dict(lot=31, buyer=1, price=79,
                                                 seller_capital_delta=-221, min_sale_price=300, blocked=True))
        self.assertEqual((row["requests"], row["tool_calls"], row["fallback"]), (1, [], False))
        self.assertEqual(g.trade_history, [])
        self.choice("sell", lot=31, buyer=1, price=300)
        self.assertEqual(bot_step(g)["price"], 300)
        self.assertFalse(self.decisions()[-1]["sale_check"]["blocked"])

    def test_sale_guard_checks_actual_price_after_tool_call(self):
        g = self.game(use_tools=True)
        g.owners[31] = 0
        self.remaining.append({"tool_calls": [
            dict(id="trade", type="function", function=dict(name="evaluate_trade",
                                                            arguments='{"lot":31,"price":300}'))
        ]})
        self.choice("sell", lot=31, buyer=1, price=79)
        self.assertEqual(self.s.choose_action(g), {"type": "roll"})
        row, = self.decisions()
        self.assertEqual(row["tool_calls"][0]["result"]["price"], 300)
        self.assertEqual(row["tool_calls"][0]["result"]["my_role"], "seller")
        self.assertIn("sell(lot, buyer, price)", self.payloads[1]["messages"][0]["content"])
        self.assertEqual(row["sale_check"]["price"], 79)
        self.assertEqual((row["requests"], self.s.tool_calls), (2, 1))

    def test_sale_guard_checks_replies_only_as_seller(self):
        g = self.game(use_tools=False)
        g.owners[31] = 0
        g.active = 1
        self.assertTrue(g.apply(dict(type="offer", lot=31, price=79)))
        for kind, args in [("accept", {}), ("counter", {"price": 100})]:
            self.choice(kind, **args)
            self.assertEqual(self.s.choose_action(g), {"type": "reject"})
        self.choice("counter", price=300)
        self.assertEqual(bot_step(g), {"type": "counter", "price": 300})
        self.assertTrue(g.apply(dict(type="reject")))
        g.owners[31] = 1
        self.assertTrue(g.apply(dict(type="sell", lot=31, buyer=0, price=79)))
        self.choice("accept")
        self.assertEqual(bot_step(g), {"type": "accept"})
        self.assertNotIn("sale_check", self.decisions()[-1])

    def test_mortgaged_sale_guard_also_applies_to_fallback(self):
        g = self.game(max_requests=0)
        g.owners[31] = 0
        g.actor.cash = 79  # Денег на автоматический выкуп залога не хватает.
        g.mortgaged[31] = True
        t = BOARD[31]
        value = t.price - t.mortgage - t.interest
        for price, expected in [(value - 1, "roll"), (value, "sell")]:
            sale = dict(type="sell", lot=31, buyer=1, price=price)
            with patch.object(self.s.fallback_bot, "choose_action", return_value=sale):
                self.assertEqual(self.s.choose_action(g)["type"], expected)
            self.assertEqual(self.s.last_diagnostic["sale_check"]["seller_capital_delta"], price - value)
        self.assertFalse(self.http.called)

    def test_price_after_rejection_and_tool_result_are_logged_before_the_move(self):
        g = self.game(use_tools=True)
        g.actor.cash = 331
        g.owners[18], g.owners[19] = 0, 1
        self.choice("offer", lot=19, price=200)
        bot_step(g)
        self.assertTrue(g.apply({"type": "reject"}))
        args = {"lot": 19, "player": 1, "price": 331}
        self.remaining.append({"tool_calls": [
            dict(id="trade", type="function", function=dict(name="evaluate_trade",
                                                            arguments=json.dumps(args)))
        ]})
        self.choice("roll")
        bot_step(g)
        first, second = self.decisions()
        self.assertEqual(first["tool_calls"], [])
        self.assertEqual(first["action"]["price"], 200)
        self.assertEqual(second["cash"], 331)
        self.assertEqual(second["previous_offer_by_lot"], {"19": 200})
        self.assertEqual(second["source"], "llm")
        self.assertEqual(second["action"], {"type": "roll"})
        self.assertEqual(second["requests"], 2)
        self.assertNotIn("repair_reason", second)
        call, = second["tool_calls"]
        self.assertEqual(call["name"], "evaluate_trade")
        self.assertEqual(call["arguments"], args)
        self.assertEqual(call["result"]["buyer_capital_delta"], -131)
        self.assertEqual(call["result"]["buyer_cash"], 0)
        self.assertFalse(call["result"]["buyer_completes_set"])
        first_prompt = self.payloads[1]["messages"][0]["content"]
        self.assertIn("evaluate_trade", first_prompt)
        self.assertNotIn("compare_buildings", first_prompt)
        self.assertNotIn("evaluate_trade", self.payloads[2]["messages"][0]["content"])

    def test_invalid_tool_price_and_untrusted_arguments_stay_out_of_results(self):
        g = self.game(use_tools=True)
        g.owners[19] = 1
        g.actor.cash = 331
        for args in (dict(lot=19, player=1, price=350),
                     dict(lot=19, player=1, price="NOT_FOR_HISTORY")):
            g.active = 0
            g.phase = "roll"
            self.remaining.append({"tool_calls": [
                dict(id="x", type="function", function=dict(name="evaluate_trade",
                                                            arguments=json.dumps(args)))
            ]})
            self.choice("roll")
            self.s.choose_action(g)
        first, second = self.decisions()
        self.assertEqual(first["rejected_tool"]["arguments"]["price"], 350)
        self.assertIn("диапазон", first["rejected_tool"]["reason"])
        self.assertNotIn("price", second["rejected_tool"]["arguments"])
        self.assertEqual(first["tool_calls"], [])
        self.assertEqual(second["tool_calls"], [])

    def test_previous_round_offer_is_rejected_inside_tool_and_explained(self):
        g = self.game(use_tools=True)
        g.owners[11] = 1
        self.choice("offer", lot=11, price=140)
        bot_step(g)
        self.assertTrue(g.apply(dict(type="reject")))
        g._advance()
        g._advance()
        self.remaining.append({"tool_calls": [
            dict(id="rejected", type="function", function=dict(name="evaluate_trade",
                                                               arguments='{"lot":11,"price":140}'))
        ]})
        self.choice("roll")
        self.assertEqual(bot_step(g), {"type": "roll"})
        row = self.decisions()[-1]
        self.assertEqual(row["previous_offer_by_lot"], {"11": 140})
        self.assertIn("уже предлагали", row["repair_reason"])
        self.assertIn(row["repair_reason"], self.payloads[-1]["messages"][-1]["content"])
        self.assertEqual(row["tool_calls"], [])
        self.assertEqual(row["requests"], 2)

    def test_log_separates_same_seed_and_can_be_disabled(self):
        g = self.game()
        bot_step(g)
        path = self.s.decision_log.path
        self.assertEqual(self.decisions()[0]["source"], "python")
        bot_step(self.game())
        self.assertNotEqual(path, self.s.decision_log.path)
        os.environ["LLM_LOG_DIR"] = "off"
        bot_step(self.game())
        self.assertIsNone(self.s.decision_log.path)

    def test_log_io_error_does_not_change_action(self):
        os.environ["LLM_LOG_DIR"] = __file__
        with self.assertLogs("monopoly.llm", "WARNING"):
            self.assertEqual(bot_step(self.game()), {"type": "roll"})

    def test_no_tool_instructions_when_only_one_request_left(self):
        g = self.game(use_tools=True, max_requests=1)
        g.owners[19] = 1
        self.choice("roll")
        bot_step(g)
        self.assertNotIn("evaluate_trade", self.payloads[0]["messages"][0]["content"])
        self.assertEqual(self.decisions()[0]["available_tools"], [])

    def test_purchase_without_tool_stays_the_models_choice(self):
        g = self.game(use_tools=True)
        g.actor.cash = 350
        g.owners[31], g.owners[34] = 0, 1
        self.choice("offer", lot=34, price=320)
        self.assertEqual(bot_step(g), {"type": "offer", "lot": 34, "price": 320})
        row, = self.decisions()
        self.assertEqual((row["requests"], row["tool_calls"], row["fallback"]), (1, [], False))
        self.assertEqual(self.payloads[0]["tool_choice"], "auto")

    def test_buyer_sees_cash_risk_and_building_rights_for_same_price(self):
        # Ответы модели заданы в тесте. Проверяем расчёты в первом запросе.
        for cash, complete, expected_risk, action in [(350, False, 11, "reject"), (1000, True, 0, "accept")]:
            with self.subTest(cash=cash):
                g = self.game(use_tools=True)
                g.actor.pos, g.actor.cash = 31, cash
                g.owners[31] = 0
                if complete:
                    g.owners[32] = 0
                g.owners[34] = g.owners[39] = 1
                g.active = 1
                self.assertTrue(g.apply(dict(type="sell", lot=34, buyer=0, price=320)))
                self.choice(action)
                self.assertEqual(bot_step(g), {"type": action})
                first = self.payloads[-1]
                self.assertNotIn("tools", first)
                state = json.loads(first["messages"][1]["content"])["state"]
                facts = state["auto_check"]["evaluate_trade"]
                self.assertEqual(facts["cash_after"], cash - 320)
                self.assertEqual(facts["buyer_can_build"], complete)
                self.assertEqual(facts["insufficient_out_of_36"], expected_risk)
                self.assertNotIn("counters", facts)
                self.assertEqual(self.s.requests_used, 1)

    def test_auction_tool_evaluates_ceiling_before_first_bid(self):
        g = self.game(use_tools=True)
        g.actor.cash = 170
        g.phase = "auction"
        g.auction = dict(lot=23, bid=30, leader=1, next=0, dropped=[False, False])
        self.remaining.append({"tool_calls": [
            dict(id="cap", type="function", function=dict(name="evaluate_purchase", arguments='{"price":150}'))
        ]})
        self.choice("limit", amount=100)
        self.assertEqual(self.s.choose_action(g), {"type": "bid", "amount": 40})
        first, final = self.payloads
        price = first["tools"][0]["function"]["parameters"]["properties"]["price"]
        self.assertEqual((price["minimum"], price["maximum"]), (31, 170))
        self.assertIn("от 31 до 170", price["description"])
        self.assertNotIn("risk_before_bid", str(first["messages"]))
        facts = json.loads(final["messages"][-2]["content"])["tool_results"][0]["result"]
        self.assertEqual((facts["price"], facts["cash_after"]), (150, 20))
        self.assertEqual(facts["minimum_bid"]["price"], 31)
        self.assertIn("minimum_bid", final["messages"][0]["content"])
        self.assertIn("max_needed", final["messages"][0]["content"])
        self.assertEqual(self.s.last_diagnostic["model_action"], {"type": "limit", "amount": 100})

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

    def test_opening_bids_keep_reserve_and_defer_the_model(self):
        g = self.game()
        g.actor.pos = 11
        g.actor.cash = 187
        g.phase = "auction"
        g.auction = dict(lot=31, bid=0, leader=-1, next=0, dropped=[False, False])
        for bid, expected in [(0, 10), (11, 21), (32, 37)]:
            g.auction["bid"] = bid
            self.assertEqual(self.s.choose_action(g), {"type": "bid", "amount": expected})
        self.assertEqual(self.s.requests_used, 0)
        self.assertTrue(all(r["opening_cap"] == 37 for r in self.decisions()))
        g.auction["bid"] = 38
        self.choice("limit", amount=45)
        self.assertEqual(self.s.choose_action(g), {"type": "bid", "amount": 45})
        g.auction["bid"] = 46
        self.assertEqual(self.s.choose_action(g), {"type": "pass"})
        self.assertEqual(self.s.requests_used, 1)
        # На следующих торгах прежний потолок сбрасывается.
        g.auction = dict(lot=1, bid=29, leader=1, next=0, dropped=[False, False])
        self.assertEqual(self.s.choose_action(g), {"type": "bid", "amount": 30})
        self.assertEqual(self.s.requests_used, 1)

    def test_expensive_rent_stops_opening_bids(self):
        g = self.game()
        g.actor.pos, g.actor.cash = 30, 600
        g.owners[37] = g.owners[39] = 1
        g.levels[37] = g.levels[39] = 4
        g.phase = "auction"
        g.auction = dict(lot=1, bid=1, leader=1, next=0, dropped=[False, False])
        self.choice("pass")
        self.assertEqual(self.s.choose_action(g), {"type": "pass"})
        self.assertEqual(self.decisions()[0]["opening_cap"], 0)

    def test_seller_premium_is_checked_on_accept_and_counter(self):
        g = self.game()
        g.owners[1], g.owners[3] = 1, 0
        g.active = 1
        self.assertTrue(g.apply(dict(type="offer", lot=3, price=60)))
        for kind, args in [("accept", {}), ("counter", {"price": 89})]:
            self.choice(kind, **args)
            self.assertEqual(self.s.choose_action(g), {"type": "reject"})
            self.assertTrue(self.s.last_diagnostic["sale_check"]["blocked"])
        trade = json.loads(self.payloads[0]["messages"][1]["content"])["state"]["trade"]
        self.assertEqual(trade["min_sale_price"], 90)
        self.choice("counter", price=90)
        self.assertEqual(bot_step(g), {"type": "counter", "price": 90})

    def test_trade_then_build_compares_fresh_positions_on_demand(self):
        g = self.game(use_tools=True)
        g.owners[16] = g.owners[18] = 0
        g.owners[19] = 1
        g.actor.cash = 530
        g.players[1].pos = 9
        self.remaining.append({"tool_calls": [
            dict(id="price", type="function", function=dict(name="evaluate_trade",
                                                           arguments='{"lot":19,"price":200}'))
        ]})
        self.choice("offer", lot=19, price=200)
        self.assertEqual(bot_step(g)["type"], "offer")
        self.assertTrue(g.apply(dict(type="accept")))
        self.remaining.append({"tool_calls": [
            dict(id="houses", type="function", function=dict(name="compare_buildings", arguments="{}"))
        ]})
        self.choice("build", lot=16)
        self.assertEqual(bot_step(g)["type"], "build")
        before, price, after, final = self.payloads
        self.assertTrue(after["messages"][0]["content"].startswith(SYSTEM_PROMPT))
        before_view = json.loads(before["messages"][1]["content"])["state"]
        after_view = json.loads(after["messages"][1]["content"])["state"]
        self.assertEqual(before_view["race"]["i_need"][0]["with_house"], 300)
        self.assertNotIn("i_need", after_view["race"])
        self.assertEqual(after_view["players"][0]["cash"], 330)
        estimate = json.loads(price["messages"][-2]["content"])["tool_results"][0]["result"]
        self.assertEqual(estimate["buyer_cash_after_first_house"], g.actor.cash)
        self.assertEqual({t["function"]["name"] for t in after["tools"]}, {"compare_buildings", "evaluate_trade"})
        build = json.loads(after["messages"][1]["content"])["actions"]["build"]
        self.assertEqual(build["expected_gain_by_lot"], {"16": 7, "18": 4.67, "19": 4})
        self.assertNotIn("hits_out_of_36", str(after["messages"]))
        self.assertNotIn("tools", final)
        choices = json.loads(final["messages"][1]["content"])["tool_results"][0]["result"]
        self.assertEqual([x["hits_out_of_36"]["1"] for x in choices], [6, 4, 3])
        self.assertEqual((self.s.tool_calls, self.s.requests_used, self.s.fallback_count), (2, 4, 0))

    def test_funding_sale_and_purchase_are_separate_decisions(self):
        g = self.game(use_tools=True)
        g.actor.pos = 11
        g.actor.cash = 220
        g.owners[1], g.owners[3], g.owners[6] = 0, 1, 0
        self.choice("sell", lot=6, buyer=1, price=100)
        self.assertEqual(bot_step(g)["type"], "sell")
        self.assertTrue(g.apply(dict(type="accept")))
        self.choice("offer", lot=3, price=60)
        self.assertEqual(bot_step(g)["type"], "offer")
        first, second = [json.loads(p["messages"][1]["content"])["actions"] for p in self.payloads]
        self.assertEqual(first["sell"]["funding_sale"], dict(lot=6, buyer=1, price=100))
        self.assertEqual(first["offer"]["targets"][0]["shortfall"], 40)
        self.assertEqual(second["offer"]["targets"][0]["suggested_bid"], 60)
        self.assertNotIn("funding_sale", self.decisions()[1])

    def test_reuse_comparison_until_cash_or_building_changes(self):
        g = self.game(use_tools=True, max_calls_per_decision=4)
        g.owners[1] = g.owners[3] = 0
        self.remaining.append({"tool_calls": [
            dict(id="houses", type="function", function=dict(name="compare_buildings", arguments="{}"))
        ]})
        for cash in (500, 500, 501, 151):
            g.actor.cash = cash
            self.choice("roll")
            self.assertEqual(self.s.choose_action(g), {"type": "roll"})
        first, repeat, changed, poor = self.decisions()
        self.assertNotIn("tools", self.payloads[1])
        self.assertEqual(first["building_hint"]["resale_loss"], 25)
        self.assertEqual(repeat["comparison_skipped"], "unchanged")
        self.assertIn("compare_buildings", changed["available_tools"])
        self.assertEqual(poor["comparison_skipped"], "reserve")
        for row in (repeat, poor):
            self.assertNotIn("compare_buildings", row["available_tools"])
            self.assertEqual(row["requests"], 1)
        self.assertEqual(self.s.fallback_count, 0)

    def test_local_redemption_keeps_dynamic_reserve(self):
        g = self.game()
        g.owners[1] = g.owners[3] = 0
        g.mortgaged[1] = True
        g.actor.pos = 11
        g.actor.cash = 182
        self.choice("roll")
        self.assertEqual(self.s.choose_action(g), {"type": "roll"})
        g.actor.cash = 183
        self.assertEqual(self.s.choose_action(g), {"type": "redeem", "lot": 1})
        self.assertEqual(len(self.payloads), 1)

    def test_equal_hotels_need_no_extra_request(self):
        g = self.game(use_tools=True)
        for lot in (21, 23, 24):
            g.owners[lot] = 0
            g.levels[lot] = 4
        g.levels[24] = 5
        self.choice("build", lot=23)
        self.assertEqual(bot_step(g), dict(type="build", lot=23))
        request, = self.payloads
        build = json.loads(request["messages"][1]["content"])["actions"]["build"]
        self.assertEqual(build["lots"], [21, 23])
        self.assertEqual(build["hint"]["lot"], 21)
        self.assertEqual(self.decisions()[0]["auto_check"]["compare_buildings"], {"21": 0, "23": 0})
        self.assertEqual((self.s.requests_used, self.s.tool_calls, self.s.fallback_count), (1, 0, 0))

    def test_build_hint_precedes_unrelated_redeem_and_respects_choice(self):
        g = self.game(use_tools=True)
        g.owners[1] = g.owners[3] = g.owners[11] = 0
        g.mortgaged[11] = True
        self.choice("build", lot=3)
        self.assertEqual(bot_step(g), {"type": "build", "lot": 3})
        self.assertTrue(g.mortgaged[11])
        self.choice("roll")
        self.assertEqual(self.s.choose_action(g), {"type": "roll"})
        for i, lot in enumerate((3, 1)):
            data = json.loads(self.payloads[i]["messages"][1]["content"])
            tip = data["actions"]["build"]["hint"]
            self.assertEqual(tip["lot"], lot)
            self.assertIn(lot, data["actions"]["build"]["lots"])
            self.assertEqual(tip, self.decisions()[i]["building_hint"])
        self.assertEqual(self.s.tool_calls, 0)
        self.assertEqual(self.s.requests_used, 2)

    def test_bid_ceiling_once_and_independent_reconsideration(self):
        for review in (False, True):
            g = self.game(reconsider_auctions=review)
            g.phase = "auction"
            g.auction = dict(lot=1, bid=0, leader=-1, next=0, dropped=[False, False])
            g.actor.cash = 150  # Весь баланс нужен для резерва. Решение сразу у модели.
            self.choice("limit", amount=26)
            self.assertEqual(self.s.choose_action(g), {"type": "bid", "amount": 10})
            g.auction["bid"] = 11
            self.assertEqual(self.s.choose_action(g), {"type": "bid", "amount": 21})
            g.auction["bid"] = 24
            self.assertEqual(self.s.choose_action(g), {"type": "bid", "amount": 26})
            g.auction["bid"] = 27
            if review:
                self.choice("limit", amount=42)
                self.assertEqual(self.s.choose_action(g), {"type": "bid", "amount": 37})
            else:
                self.assertEqual(self.s.choose_action(g), {"type": "pass"})
            g.auction["bid"] = 42
            self.assertEqual(self.s.choose_action(g), {"type": "pass"})
            self.assertEqual(self.s.requests_used, 1 + int(review))
            first, second, *_ = self.decisions()
            self.assertEqual(first["model_action"], {"type": "limit", "amount": 26})
            self.assertEqual(first["action"], {"type": "bid", "amount": 10})
            self.assertEqual(second["source"], "python")

    def test_optional_debt_and_transfer_are_independent(self):
        for llm in (True, False):
            g = self.game(llm_debt=llm)
            g.actor.cash = 10
            g.owners[1] = g.owners[3] = 0
            g.phase = "debt"
            g.debts = [dict(payer=0, recipient=1, amount=35, move_after=False, reason="долг")]
            if llm:
                self.choice("mortgage", lot=1)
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

    def test_hotel_analysis_even_with_only_one_request(self):
        g = self.game(use_tools=True, max_requests=1)
        g.owners[16] = g.owners[18] = g.owners[19] = 0
        g.levels[16] = g.levels[18] = g.levels[19] = 4
        g.players[1].pos = 12
        self.choice("build", lot=19)
        houses = g.stock()["houses"]
        self.assertEqual(bot_step(g), dict(type="build", lot=19))
        self.assertEqual(g.stock()["houses"], houses + 4)
        body = json.loads(self.payloads[0]["messages"][1]["content"])
        hint = body["actions"]["build"]["hint"]
        self.assertEqual((hint["lot"], hint["level_after"], hint["rent_after"]), (19, 5, 1000))
        self.assertEqual(hint["reserve"], body["state"]["reserve"])
        row, = self.decisions()
        self.assertEqual(row["auto_check"]["compare_buildings"]["19"], 33.33)
        self.assertEqual((row["requests"], row["tool_calls"]), (1, []))

    def test_reply_preview_without_second_request(self):
        g = self.game(use_tools=True)
        g.owners[19] = 1
        g.active = 1
        self.assertTrue(g.apply(dict(type="sell", lot=19, buyer=0, price=331)))
        self.choice("reject")
        self.assertEqual(bot_step(g), dict(type="reject"))
        row, = self.decisions()
        self.assertEqual(row["auto_check"]["evaluate_trade"]["capital_delta"], -131)
        self.assertEqual(row["requests"], 1)
        self.assertEqual(row["tool_calls"], [])

    def test_fixed_price_station_is_one_compact_decision(self):
        g = self.game(use_tools=True, max_calls_per_decision=2)
        self.s.settings.update(OPENROUTER_MODEL="mistralai/mistral-5-nano")
        g.phase = "buy"
        g.actor.pos, g.actor.cash = 35, 966
        self.s.memory.plan = dict(text="Купить станцию", until=5)
        self.choice("auction")
        self.assertEqual(bot_step(g), {"type": "auction"})
        request, = self.payloads
        self.assertNotIn("tools", request)
        props = request["response_format"]["json_schema"]["schema"]["properties"]
        self.assertEqual(props, {"action": {"type": "string", "enum": ["auction", "buy"]}})
        state = json.loads(request["messages"][1]["content"])["state"]
        self.assertNotIn("board", state)
        self.assertEqual(state["plan"], self.s.memory.plan)
        self.assertEqual(state["group_owners"], {"5": -1, "15": -1, "25": -1})
        check = state["auto_check"]["evaluate_purchase"]
        self.assertEqual((check["price"], check["cash_after"], check["insufficient_out_of_36"]), (200, 766, 0))
        self.assertEqual(self.decisions()[0]["auto_check"], state["auto_check"])
        self.assertEqual((self.s.tool_calls, self.s.model_decisions, self.s.requests_used), (0, 1, 1))

    def test_buy_without_tools_still_has_price(self):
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
                        id="x", type="function", function=dict(name="compare_buildings", arguments="{}")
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
        result = run("evaluate_trade", dict(lot=1, player=1, price=125), state, options, [])
        self.assertEqual(result["buyer_cash"], g.actor.cash - 125 - BOARD[1].interest)
        self.assertEqual(result["seller_cash"], g.players[1].cash + 125)
        self.assertEqual(result["mortgage_interest"], BOARD[1].interest)
        g.apply({"type": "offer", "price": 125, "lot": 1})
        g.apply({"type": "reject"})
        fact = run("evaluate_trade", dict(lot=1, player=1, price=126),
                   snapshot(g), menu(g), g.trade_history)
        self.assertEqual(fact["recent_prices"], [125])

    def rejected_offer(self, price, max_requests):
        g = self.game(max_requests=max_requests)
        g.owners[3] = 0
        g.owners[1] = 1
        self.choice("offer", lot=1, price=price)
        self.assertEqual(bot_step(g), {"type": "offer", "lot": 1, "price": price})
        self.assertTrue(g.apply({"type": "reject"}))
        return g

    def test_fallback_skips_rejected_price_after_timeout(self):
        g = self.rejected_offer(price=60, max_requests=2)
        self.http.side_effect = httpx.ReadTimeout("timeout")
        self.assertEqual(bot_step(g)["type"], "roll")
        self.assertEqual((self.s.failed_requests, self.s.fallback_count), (1, 1))
        row = self.decisions()[-1]
        self.assertTrue(row["fallback"])
        self.assertEqual(row["source"], "fallback")
        self.assertIn("error", row)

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
        g.phase = "roll"
        g.owners[19] = 1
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
        self.choice("roll")
        self.s.choose_action(g)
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
        self.choice("roll")
        self.s.choose_action(g)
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
        self.assertNotIn("tools", first)
        for request in (first, second):
            state = json.loads(request["messages"][1]["content"])["state"]
            self.assertEqual(state["nominal"], BOARD[11].price)
            self.assertNotIn("board", state)
        self.assertNotIn("tools", second)
        self.assertTrue(second["response_format"]["json_schema"]["strict"])
        row, = self.decisions()
        self.assertEqual((row["token_limit"], row["reasoning_tokens"]), (2048, 2047))
        self.assertEqual((row["source"], row["requests"]), ("llm", 2))
        self.assertEqual(self.s.fallback_count, 0)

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
        g.phase = "auction"
        g.auction = dict(lot=11, bid=100, leader=1, next=0, dropped=[False, False])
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
        self.choice("limit", amount=140)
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
        self.remaining.append({"content": '```json\n{"action":"buy"}\n```'})
        self.assertEqual(bot_step(g), {"type": "buy"})
        self.assertEqual(self.s.requests_used, 1)

    def test_double_invalid_reply_one_safe_retry_then_fallback(self):
        g = self.groq_game(max_calls_per_decision=4)
        self.remaining.extend([{"content": "not JSON DO_NOT_COPY"}, {"content": '{"id":999}'}])
        self.assertEqual(bot_step(g), {"type": "buy"})
        self.assertNotIn("DO_NOT_COPY", str(self.payloads[-1]))
        self.assertIn("тип действия", self.s.last_diagnostic["error"])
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

    def test_id_rejected_then_semantic_move_applied(self):
        g = self.groq_game()
        self.remaining.append({"content": '{"id":0}'})
        self.choice("auction")
        self.assertEqual(bot_step(g), {"type": "auction"})
        self.assertEqual((self.s.requests_used, self.s.failed_requests, self.s.fallback_count), (2, 1, 0))
        first = self.payloads[0]
        self.assertNotIn('{"id":0}', first["messages"][0]["content"])
        self.assertEqual(json.loads(first["messages"][1]["content"])["actions"],
                         {"buy": {}, "auction": {}})
        props = first["response_format"]["json_schema"]["schema"]["properties"]
        self.assertEqual(props, {"action": {"type": "string", "enum": ["auction", "buy"]}})

    def test_nano_reply_timeout_retries_only_the_command_with_original_price(self):
        g = self.game(use_tools=True, max_calls_per_decision=2)
        self.s.settings.update(OPENROUTER_MODEL="mistralai/mistral-5-nano", OPENROUTER_MAX_TOKENS="4096")
        g.round = 3
        g.owners[8] = 0
        g.active = 1
        self.s.memory.plan = dict(text="Удержать улицу", until=6)
        self.assertTrue(g.apply(dict(type="offer", lot=8, price=150)))
        self.remaining.append(httpx.Response(200, json={
            "choices": [{"finish_reason": "length", "message": {"content": ""}}]
        }))
        self.choice("accept")
        self.assertEqual(bot_step(g), dict(type="accept"))
        first, retry = self.payloads
        self.assertNotIn("tools", first)
        self.assertNotIn("tools", retry)
        props = retry["response_format"]["json_schema"]["schema"]["properties"]
        self.assertEqual(set(props), {"action", "price"})
        initial, short = [json.loads(p["messages"][1]["content"]) for p in (first, retry)]
        self.assertNotIn("board", initial["state"])
        self.assertNotIn("board", short["state"])
        self.assertNotIn("tool_results", short)
        self.assertEqual(short["actions"], initial["actions"])
        self.assertEqual(short["state"]["trade"]["price"], 150)
        self.assertEqual(short["state"]["auto_check"]["evaluate_trade"]["capital_delta"], 50)
        self.assertEqual(short["state"]["memory"]["plan"], self.s.memory.plan)
        self.assertNotIn("prediction", retry["messages"][0]["content"])
        self.assertEqual((self.s.requests_used, self.s.fallback_count), (2, 0))

    def test_nano_three_offers_one_request_each_and_free_counter_price(self):
        g = self.game(use_tools=True, max_calls_per_decision=2)
        self.s.settings.update(OPENROUTER_MODEL="mistralai/mistral-5-nano", OPENROUTER_PROVIDER="Mistral")
        g.round = 3
        g.owners[8] = 0
        g.active = 1
        self.s.memory.plan = dict(text="Сохранить участок 8", until=5)
        for i, (price, counter) in enumerate([(100, 200), (150, 178), (151, 160)]):
            self.assertTrue(g.apply(dict(type="offer", lot=8, price=price)))
            self.choice("counter", price=counter)
            self.assertEqual(bot_step(g), dict(type="counter", price=counter))
            request = self.payloads[i]
            self.assertNotIn("tools", request)
            body = json.loads(request["messages"][1]["content"])
            state = body["state"]
            self.assertNotIn("board", state)
            self.assertEqual(state["memory"]["plan"], self.s.memory.plan)
            self.assertEqual(state["trade"]["price"], price)
            facts = state["auto_check"]["evaluate_trade"]
            self.assertEqual(facts["capital_delta"], price - 100)
            examples = [row["price"] for row in facts["counters"]]
            if i == 0:
                self.assertEqual(examples, [150, 200])
                self.assertNotIn("negotiation", state)
            else:
                previous = state["negotiation"]
                self.assertEqual(previous["difference"], [50, 1][i-1])
                self.assertEqual(previous["rejected_counter"], [200, 178][i-1])
                self.assertTrue(all(price < v < previous["rejected_counter"] for v in examples))
                self.assertNotIn(counter, examples)
                props = request["response_format"]["json_schema"]["schema"]["properties"]
                self.assertEqual(set(props), {"action", "price"})
            self.assertTrue(g.apply(dict(type="reject")))
        self.assertEqual((self.s.requests_used, self.s.fallback_count, self.s.tool_calls), (3, 0, 0))

    def test_counter_examples_obey_premium_and_buyer_cash(self):
        g = self.game(use_tools=True)
        g.owners[1], g.owners[3] = 0, 1
        g.active = 1
        g.actor.cash = 95
        self.assertTrue(g.apply(dict(type="offer", lot=1, price=60)))
        self.choice("counter", price=94)
        self.assertEqual(bot_step(g), dict(type="counter", price=94))
        facts = self.decisions()[0]["auto_check"]["evaluate_trade"]
        self.assertEqual([x["price"] for x in facts["counters"]], [90, 95])

    def test_expensive_purchase_compared_before_first_reply(self):
        g = self.game(use_tools=True, max_requests=2)
        g.owners[11] = 1
        g.active = 1
        self.assertTrue(g.apply(dict(type="sell", lot=11, buyer=0, price=1140)))
        self.choice("reject")
        self.assertEqual(bot_step(g), {"type": "reject"})
        first, = self.payloads
        self.assertNotIn("tools", first)
        facts = json.loads(first["messages"][1]["content"])["state"]["auto_check"]["evaluate_trade"]
        self.assertEqual(facts["capital_delta"], -1000)
        self.assertEqual((self.s.requests_used, self.s.fallback_count), (1, 0))

    def test_tool_final_schema_omits_notes(self):
        g = self.game(use_tools=True, max_calls_per_decision=2)
        self.s.settings.update(OPENROUTER_MODEL="mistralai/mistral-5-nano")
        g.owners[19] = 1
        self.remaining.append({"tool_calls": [
            dict(id="price", type="function", function=dict(name="evaluate_trade",
                                                            arguments='{"lot":19,"price":200}'))
        ]})
        self.choice("offer", lot=19, price=200)
        self.assertEqual(bot_step(g)["type"], "offer")
        first, final = self.payloads
        self.assertIn("tools", first)
        self.assertNotIn("tools", final)
        props = final["response_format"]["json_schema"]["schema"]["properties"]
        for key in ("plan", "prediction", "hypothesis"):
            self.assertNotIn(key, props)
            self.assertNotIn(key, final["messages"][0]["content"])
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
