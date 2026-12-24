import json
import os
from unittest.mock import patch
import httpx
from engine import BOARD
from bots.bots import bot_step
from bots.llm.tools import run
from bots.llm.state import snapshot, menu
from .agent_case import AgentCase


class AgentTests(AgentCase):
    def test_style_is_optional_and_does_not_override_a_decision(self):
        style = "Собирай станции"
        g = self.game(style=style)
        g.owners[5] = 1
        self.choice("roll")
        self.assertEqual(self.s.choose_action(g), {"type": "roll"})
        first = json.loads(self.payloads[0]["messages"][1]["content"])
        self.assertEqual(first["style"], style)
        self.assertEqual(self.decisions()[0]["style"], style)
        self.assertNotIn(style, self.payloads[0]["messages"][0]["content"])
        self.assertNotIn("_style", first["state"])
        g = self.game()
        g.owners[5] = 1
        self.choice("roll")
        self.s.choose_action(g)
        other = json.loads(self.payloads[1]["messages"][1]["content"])
        self.assertNotIn("style", other)
        self.assertEqual(first["actions"], other["actions"])

    def test_style_survives_short_retry(self):
        g = self.game(style="Строй дома", max_calls_per_decision=3)
        g.owners[5] = 1
        self.choice("invalid")
        self.choice("invalid")
        self.choice("roll")
        self.assertEqual(self.s.choose_action(g), {"type": "roll"})
        self.assertEqual(len(self.payloads), 3)
        for request in self.payloads:
            self.assertIn("Строй дома", request["messages"][1]["content"])

    def test_short_retry_explains_what_the_buyer_can_build_without_forbidding_sale(self):
        g = self.game(use_tools=True, max_calls_per_decision=3)
        g.owners[37] = 0
        g.owners[39] = 1
        self.choice("invalid")
        self.choice("invalid")
        self.choice("sell", lot=37, buyer=1, price=450)
        self.assertEqual(self.s.choose_action(g), dict(type="sell", lot=37, buyer=1, price=450))
        for request in (self.payloads[0], self.payloads[2]):
            data = json.loads(request["messages"][1]["content"])
            street = data["focus"]["sell_unlocks"][0]
            self.assertEqual((street["buyer"], street["lot"]), (1, 37))
            self.assertEqual(street["rent_three_each"]["37"], BOARD[37].rents[3])
            self.assertEqual(street["cost_three_each"], 3 * (BOARD[37].build + BOARD[39].build))

    def test_style_bounds(self):
        for value in (42, {}, "A" * 401):
            with self.assertRaises(ValueError):
                self.game(style=value)

    def test_style_defaults_for_web_and_override_for_tournament(self):
        with patch.dict(os.environ, {"LLM_STYLE": "Собирай улицы"}):
            self.game()
            self.assertEqual(self.s.style, "Собирай улицы")
            self.game(style="")
            self.assertEqual(self.s.style, "")
            self.game(style="Копи на строительство")
            self.assertEqual(self.s.style, "Копи на строительство")

    def test_gemma_retries_invalid_purchase_with_schema(self):
        g = self.game(max_calls_per_decision=3)
        self.s.settings.update(OPENROUTER_MODEL="google/gemma-4-26b-a4b-it",
                               OPENROUTER_PROVIDER="darkbloom/int4")
        g.actor.pos = 11
        g.phase = "buy"
        self.choice("buy", lot=11, price=140)
        self.choice("buy")
        self.assertEqual(self.s.choose_action(g), {"type": "buy"})
        self.assertEqual(self.payloads[-1]["response_format"]["type"], "json_schema")
        self.assertEqual(self.s.fallback_count, 0)

    def test_loan_schema_and_short_retry_keep_choice_with_gemma(self):
        from bots.llm.agent import _decision_schema
        allowed = {"mortgage": {"lot_to_bank_amount": {5: 100, 8: 50}}}
        schema = _decision_schema(allowed, [], flat=True)
        self.assertEqual(schema["properties"]["lot"], {"type": "integer", "enum": [5, 8]})
        g = self.game(max_calls_per_decision=3)
        self.s.settings.update(OPENROUTER_MODEL="google/gemma-4-26b-a4b-it",
                               OPENROUTER_PROVIDER="darkbloom/int4")
        g.owners[5] = 0
        g.actor.pos = 11
        g.phase = "buy"
        self.choice("buy", lot=11)
        self.choice("buy", lot=11)
        self.remaining.append({"content": json.dumps({"move": {"action": "mortgage", "lot": 5}})})
        self.assertEqual(self.s.choose_action(g), {"type": "mortgage", "lot": 5})
        self.assertEqual(len(self.payloads), 3)
        self.assertIn("внутри объекта move", self.payloads[-1]["messages"][0]["content"])
        self.assertTrue(self.s.last_diagnostic["short_retry"])

    def test_chosen_price_can_differ_from_evaluated_price(self):
        g = self.game(use_tools=True)
        g.owners[31] = 0
        self.remaining.append({"tool_calls": [
            dict(id="trade", type="function", function=dict(name="evaluate_trade",
                                                            arguments='{"lot":31,"price":300}'))
        ]})
        self.choice("sell", lot=31, buyer=1, price=79)
        self.assertEqual(self.s.choose_action(g)["price"], 79)
        row, = self.decisions()
        self.assertEqual(row["tool_calls"][0]["result"]["price"], 300)
        self.assertEqual(row["tool_calls"][0]["result"]["my_role"], "seller")
        self.assertIn("sell(lot, buyer, price)", self.payloads[1]["messages"][0]["content"])
        self.assertEqual(row["model_action"]["price"], 79)
        self.assertEqual((row["requests"], self.s.tool_calls), (2, 1))

    def test_both_parties_control_their_replies(self):
        g = self.game(use_tools=False)
        g.owners[31] = 0
        g.active = 1
        self.assertTrue(g.apply(dict(type="offer", lot=31, price=79)))
        for kind, args in [("accept", {}), ("counter", {"price": 100})]:
            self.choice(kind, **args)
            self.assertEqual(self.s.choose_action(g), {"type": kind, **args})
        self.choice("counter", price=300)
        self.assertEqual(bot_step(g), {"type": "counter", "price": 300})
        self.assertTrue(g.apply(dict(type="reject")))
        g.owners[31] = 1
        self.assertTrue(g.apply(dict(type="sell", lot=31, buyer=0, price=79)))
        self.choice("accept")
        self.assertEqual(bot_step(g), {"type": "accept"})
        self.assertNotIn("sale_check", self.decisions()[-1])

    def test_mortgaged_sale_tool_shows_loss_without_enforcing_minimum(self):
        g = self.game()
        g.owners[31] = 0
        g.mortgaged[31] = True
        t = BOARD[31]
        value = t.price - t.mortgage - t.interest
        for price in (value - 1, value):
            trade = run("evaluate_trade", dict(lot=31, price=price), snapshot(g), menu(g), [])
            self.assertEqual(trade["seller_capital_delta"], price - value)
            self.choice("sell", lot=31, buyer=1, price=price)
            self.assertEqual(self.s.choose_action(g)["price"], price)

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

    def test_previous_round_offer_is_evidence_not_a_ban(self):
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
        self.assertNotIn("previous_offer_by_lot", row)
        self.assertEqual(row["tool_calls"][0]["result"]["price"], 140)
        info = json.loads(self.payloads[1]["messages"][1]["content"])["state"]["memory"]
        self.assertEqual(info["opponents"]["1"]["my_last_offers"]["11"]["reply"], "reject")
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
        # Ответы модели заданы в тесте. Проверяем, какие данные реально попадают во второй запрос.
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
                self.remaining.append({"tool_calls": [
                    dict(id="trade", type="function", function=dict(name="evaluate_trade",
                                                                    arguments='{"price":320}'))
                ]})
                self.choice(action)
                self.assertEqual(bot_step(g), {"type": action})
                first, final = self.payloads[-2:]
                self.assertIn("evaluate_trade(price)", first["messages"][0]["content"])
                self.assertNotIn("tools", final)
                self.assertIn("insufficient_out_of_36", final["messages"][0]["content"])
                facts = json.loads(final["messages"][-2]["content"])["tool_results"][0]["result"]
                self.assertEqual(facts["my_role"], "buyer")
                self.assertEqual(facts["buyer_cash"], cash - 320)
                self.assertEqual(facts["buyer_can_build_in_group"], complete)
                self.assertEqual(facts["next_roll_without_cards"]["insufficient_out_of_36"], expected_risk)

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
        self.assertNotIn("max_needed", final["messages"][0]["content"])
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
        self.assertTrue(all("opening_cap" not in r for r in self.decisions()))
        g.auction = dict(lot=1, bid=29, leader=1, next=0, dropped=[False, False])
        self.choice("pass")
        self.assertEqual(self.s.choose_action(g), {"type": "pass"})
        self.assertEqual(self.s.requests_used, 2)

    def test_model_can_pass_before_any_opening_bid(self):
        g = self.game()
        g.actor.pos, g.actor.cash = 30, 600
        g.owners[37] = g.owners[39] = 1
        g.levels[37] = g.levels[39] = 4
        g.phase = "auction"
        g.auction = dict(lot=1, bid=1, leader=1, next=0, dropped=[False, False])
        self.choice("pass")
        self.assertEqual(self.s.choose_action(g), {"type": "pass"})
        self.assertEqual(self.decisions()[0]["source"], "llm")

    def test_seller_can_accept_or_counter_without_minimum_premium(self):
        g = self.game()
        g.owners[1], g.owners[3] = 1, 0
        g.active = 1
        self.assertTrue(g.apply(dict(type="offer", lot=3, price=60)))
        for kind, args in [("accept", {}), ("counter", {"price": 89})]:
            self.choice(kind, **args)
            self.assertEqual(self.s.choose_action(g), {"type": kind, **args})
            self.assertNotIn("sale_check", self.s.last_diagnostic)
        trade = json.loads(self.payloads[0]["messages"][1]["content"])["state"]["trade"]
        self.assertNotIn("min_sale_price", trade)
        self.choice("counter", price=90)
        self.assertEqual(bot_step(g), {"type": "counter", "price": 90})

    def test_trade_then_build_uses_fresh_positions_and_each_tool_is_optional(self):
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
        before, price, after, houses = self.payloads
        before_view = json.loads(before["messages"][1]["content"])["state"]
        after_view = json.loads(after["messages"][1]["content"])["state"]
        self.assertEqual(before_view["race"]["i_need"][0]["with_house"], 300)
        self.assertNotIn("i_need", after_view["race"])
        self.assertEqual(after_view["players"][0]["cash"], 330)
        estimate = json.loads(price["messages"][-2]["content"])["tool_results"][0]["result"]
        self.assertEqual(estimate["buyer_cash_after_first_house"], g.actor.cash)
        self.assertNotIn("hits_out_of_36", str(after["messages"]))
        choices = json.loads(houses["messages"][-2]["content"])["tool_results"][0]["result"]
        self.assertEqual([x["hits_out_of_36"]["1"] for x in choices], [6, 4, 3])
        self.assertEqual((self.s.tool_calls, self.s.requests_used, self.s.fallback_count), (2, 4, 0))

    def test_building_or_redeeming_is_decided_by_model(self):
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
            self.assertNotIn("hint", data["actions"]["build"])
            self.assertIn(lot, data["actions"]["build"]["lots"])
            self.assertIn("redeem", data["actions"])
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

    def test_old_tournament_flags_leave_debt_and_transfer_to_the_model(self):
        for llm in (True, False):
            g = self.game(llm_debt=llm)
            g.actor.cash = 10
            g.owners[1] = g.owners[3] = 0
            g.phase = "debt"
            g.debts = [dict(payer=0, recipient=1, amount=35, move_after=False, reason="долг")]
            self.choice("mortgage", lot=1)
            self.assertEqual(bot_step(g)["type"], "mortgage")
            self.assertEqual(self.s.requests_used, 1)
            g = self.game(llm_redeem=llm)
            g.owners[1] = 0
            g.mortgaged[1] = True
            g.trade = {"lot": 1, "from": 0, "to": 1, "price": 90}
            g.phase = "transfer"
            self.choice("keep_mortgage")
            self.assertEqual(bot_step(g)["type"], "keep_mortgage")
            self.assertEqual(self.s.requests_used, 1)

    def test_malformed_decision_does_not_move(self):
        g = self.game(max_calls_per_decision=1)
        g.phase = "buy"
        g.actor.pos = 11
        self.remaining.append({"content": '{"id":true}'})
        with self.assertRaisesRegex(ValueError, "Ход не сделан"):
            bot_step(g)
        self.assertEqual(g.owners[11], -1)
        self.assertEqual(
            (self.s.model_decisions, self.s.failed_requests, self.s.fallback_count), (0, 1, 0)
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
                        function=dict(name="evaluate_purchase", arguments=json.dumps({"price": BOARD[g.actor.pos].price})),
                    )
                ],
            }
        )
        self.choice("auction")
        self.assertEqual(bot_step(g), {"type": "auction"})
        p, q = self.payloads
        self.assertNotIn("tools", q)
        self.assertNotIn("insufficient_out_of_36", str(p["messages"]))
        facts = json.loads(q["messages"][-2]["content"])["tool_results"][0]
        self.assertEqual(facts["tool"], "evaluate_purchase")
        self.assertEqual(facts["result"]["next_roll_without_cards"]["insufficient_out_of_36"], 0)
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

    def test_timeout_keeps_negotiation_open_for_same_model(self):
        g = self.rejected_offer(price=60, max_requests=2)
        self.http.side_effect = httpx.ReadTimeout("timeout")
        with self.assertRaisesRegex(ValueError, "Тайм-аут"):
            bot_step(g)
        self.assertEqual((self.s.failed_requests, self.s.fallback_count), (1, 0))
        self.assertEqual((g.active, g.phase), (0, "roll"))
        self.assertEqual(g.trade_history[-1]["type"], "reject")

    def test_no_offer_when_budget_runs_out(self):
        g = self.rejected_offer(price=80, max_requests=1)
        with self.assertRaisesRegex(ValueError, "бюджет"):
            bot_step(g)
        self.assertEqual((self.s.budget_exhaustions, self.http.call_count), (1, 1))

    def test_no_budget_no_network(self):
        g = self.game(max_requests=0)
        g.phase = "buy"
        g.actor.pos = 11
        with self.assertRaisesRegex(ValueError, "бюджет"):
            bot_step(g)
        self.assertEqual(
            (self.s.budget_exhaustions, self.s.fallback_count, self.http.call_count), (1, 0, 0)
        )
