"""Переговоры на реальном движке. Вызовы модели заменены ответами из теста."""

import json
import unittest
from unittest.mock import patch

from bots.bots import BOTS, BotConfig
from bots.strategy_agent.negotiator import apply_terms, empty_plan, market_view
from engine import BOARD
from play import catalog, new_session, table
from tournament import play_game


class NegotiationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("bots.strategy_agent.negotiator.key", return_value="dummy"))
        self.enterContext(patch("httpx.post", side_effect=AssertionError("network")))
        self.session = new_session({"bots": ["strategy_agent"], "seed": 81})
        self.g = self.session.game
        self.g.logger = None
        self.g.active = 1
        self.agent = self.g.actor.strategy

    def test_selectable_and_offline_variant(self):
        self.assertIn("strategy_agent", catalog()["bots"])
        self.assertIn("strategy_agent", BOTS)
        self.assertEqual(table(self.session)["players"][1]["planner"]["model"], "Gemma")
        self.assertIn("strategy_sonnet", BOTS)

    def test_tournament_uses_real_client_with_mocked_transport(self):
        roster = [BotConfig("X", "strategy_agent", {"model": "gemma"}),
                  BotConfig("E", "experienced", {}), BotConfig("M", "math", {})]
        with patch("bots.strategy_agent.model.key", return_value="dummy"), patch("httpx.post") as post:
            post.return_value.json.return_value = {
                "usage": {"cost": 0.0001},
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({
                    "buy": {"P2": {"rail": 150}}, "reason": "Повышаю цену"
                })}}],
            }
            row = play_game(roster, seed=86600000).bots[0]
            self.assertGreater(post.call_count, 0)
            self.assertLessEqual(post.call_count, 4)
            self.assertEqual(row.llm_requests, post.call_count)
            self.assertEqual(row.llm_model_decisions, post.call_count)
            self.assertEqual(row.llm_errors, 0)
            self.assertEqual(row.llm_local_decisions + row.llm_model_decisions, row.action_count)
        fresh = roster[0].create(0, 3).strategy
        self.assertFalse(fresh.history)
        self.assertIsNone(fresh.player)
        self.assertEqual(fresh.client.calls, 0)

    def test_equal_opening_then_custom_model(self):
        for model, label in catalog()["trade_models"].items():
            with self.subTest(model=model):
                session = new_session({"bots": ["strategy_agent"], "seed": 81,
                                       "negotiator": {"model": model}})
                game = session.game
                game.logger = None
                game.active, game.owners[5] = 1, 0
                bot = game.actor.strategy
                self.assertEqual(table(session)["players"][1]["planner"]["model"], label)
                self.assertFalse(bot.summary(game)["pending"])
                with patch.object(bot.client, "ask", return_value={
                    "buy": {"P1": {"rail": 110}}, "reason": "Учитываю встречную цену",
                }) as ask:
                    first = bot.choose_action(game)
                    ask.assert_not_called()
                    self.assertEqual(first["price"], 200)
                    self.assertTrue(game.apply(first))
                    self.assertTrue(game.apply({"type": "counter", "price": 209}))
                    self.assertTrue(bot.summary(game)["pending"])
                    self.assertEqual(bot.choose_action(game), {"type": "accept"})
                    ask.assert_called_once()

    def test_style_sent_on_every_call_only_to_selected_agent(self):
        note = "Хочу сеть станций. Не продавай участки."
        session = new_session({"bots": ["strategy_agent"], "seed": 85,
                               "negotiator": {"model": "oss", "instruction": note}})
        game = session.game
        game.logger = None
        game.active, game.owners[5] = 1, 0
        bot = game.actor.strategy
        self.assertEqual(bot.client.request_payload([])["model"], "openai/gpt-oss-120b")
        self.assertEqual(table(session)["players"][1]["planner"]["instruction"], note)
        self.assertEqual(self.agent.instruction, "")
        with patch.object(bot.client, "ask", side_effect=[
                {"buy": {"P1": {"rail": 160}}, "reason": "Собираю станции"},
                {"buy": {"P1": {"rail": 190}}, "reason": "Увеличиваю ставку"}]) as ask:
            initial = bot.choose_action(game)
            self.assertEqual(initial["price"], 320)
            self.assertTrue(game.apply(initial))
            self.assertTrue(game.apply({"type": "counter", "price": 360}))
            self.assertEqual(bot.choose_action(game), {"type": "accept"})
            self.assertEqual(ask.call_count, 2)
            for call in ask.call_args_list:
                system, user = call.args[0]
                self.assertNotIn(note, system["content"])
                self.assertEqual(json.loads(user["content"])["style"], note)

    def test_invalid_settings_rejected(self):
        for bad in [{"model": "unknown"}, {"instruction": 1}, {"model": []},
                    {"instruction": "x" * (catalog()["instruction_limit"] + 1)}, False]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                new_session({"bots": ["strategy_agent"], "seed": 81, "negotiator": bad})
        with self.assertRaises(ValueError):
            new_session({"bots": ["smart"], "seed": 81, "negotiator": {"model": "oss"}})

    def test_numeric_prices_are_checked_and_scoped_to_style_mode(self):
        plan = empty_plan(2, 1)
        reply = {"buy": {"P1": 150}, "sell": {"P1": 0}}
        _, _, skipped = apply_terms(plan, reply, {"P1"})
        self.assertEqual(skipped["invalid"], 2)
        new, _, skipped = apply_terms(plan, reply, {"P1"}, shorthand=True)
        self.assertEqual(new.contract("P1", "rail")[1], 150)
        self.assertFalse(new.contract("P1", "finish"))
        self.assertFalse(any(skipped.values()))
        for value in (True, 301, -5):
            _, _, skipped = apply_terms(plan, {"buy": {"P1": value}}, {"P1"}, shorthand=True)
            self.assertEqual(skipped["invalid"], 1)

    def test_first_offer_and_privacy(self):
        g = self.g
        g.active = 0
        g.owners[1] = 1
        self.agent.instruction = "Торгуйся"
        g.players[0].name = "private-user-name"
        self.assertTrue(g.apply({"type": "offer", "lot": 1, "price": 60}))
        with patch.object(self.agent.client, "ask", return_value={
            "sell": {"P1": {"single": "153"}}, "reason": "Выше номинала",
        }) as ask:
            response = self.agent.choose_action(g)
        self.assertEqual(response, {"type": "counter", "price": 92})
        self.assertTrue(g.apply(response))
        raw = ask.call_args.args[0][1]["content"]
        for private in ("private-user-name", "rng", "seed", "strategy_code", "dummy"):
            self.assertNotIn(private, raw)
        self.assertEqual(json.loads(raw)["incoming"]["side"], "sell")

    def test_same_observations_and_price_rules_for_all_opponents(self):
        requests = []
        for rival in ("arena", "math", "experienced", "build"):
            g = new_session({"bots": ["strategy_agent", rival], "seed": 81}).game
            g.logger = None
            g.active, g.round = 1, 3
            agent = g.actor.strategy
            agent.instruction = "Торгуйся"
            with patch.object(agent.client, "ask", return_value={"buy": {}, "reason": "Жду"}) as ask:
                agent.choose_action(g)
            requests.append(ask.call_args.args[0])
        self.assertTrue(all(r == requests[0] for r in requests))

    def test_station_cannot_be_sold_even_if_requested_by_model(self):
        g = self.g
        self.agent.instruction = "Не продавай станции"
        g.active, g.owners[5] = 0, 1
        self.assertTrue(g.apply({"type": "offer", "lot": 5, "price": 1200}))
        with patch.object(self.agent.client, "ask", return_value={
            "sell": {"P1": {"station": 100}}, "reason": "Продать станцию",
        }):
            self.assertEqual(self.agent.choose_action(g), {"type": "reject"})
        self.assertEqual(self.agent.history[0]["skipped"]["invalid"], 1)

    def test_exact_counter_price_and_no_review_of_own_refusal(self):
        g = self.g
        g.owners[5] = 0
        g.round = 2
        responses = [{"buy": {"P1": {"rail": price}}, "reason": "Станция"} for price in (105,)]
        with patch.object(self.agent.client, "ask", side_effect=responses) as ask:
            self.assertTrue(g.apply(self.agent.choose_action(g)))
            self.assertTrue(g.apply({"type": "counter", "price": 209}))
            self.assertEqual(self.agent.choose_action(g), {"type": "accept"})
            view = json.loads(ask.call_args.args[0][1]["content"])
            self.assertEqual(view["incoming"]["minimum_bid_pct"], 105)
            self.assertEqual(view["history"][-1][-1], 104.5)
            # Отдельная ветка той же позиции, где покупатель решил отказаться.
            self.assertTrue(g.apply({"type": "reject"}))
            self.assertIsNone(self.agent.trigger(g))

    def test_no_key_means_fixed_prices(self):
        with patch("bots.strategy_agent.negotiator.key", return_value=""):
            g = new_session({"bots": ["strategy_agent"], "seed": 81}).game
        g.logger = None
        g.active, g.round, g.owners[5] = 1, 3, 0
        bot = g.actor.strategy
        self.assertTrue(g.apply(bot.choose_action(g)))
        self.assertEqual(g.trade["price"], 200)
        self.assertTrue(g.apply({"type": "counter", "price": 210}))
        self.assertEqual(bot.choose_action(g)["type"], "reject")
        self.assertEqual(bot.client.calls, 0)
        self.assertTrue(bot.paused)

    def test_failed_call_keeps_existing_plan(self):
        g = self.g
        g.owners[5] = 0
        self.assertTrue(g.apply(self.agent.choose_action(g)))
        self.assertTrue(g.apply({"type": "counter", "price": 220}))
        with patch.object(self.agent.client, "ask", side_effect=RuntimeError("network")):
            self.assertEqual(self.agent.choose_action(g)["type"], "reject")
        self.assertTrue(self.agent.paused)
        self.assertEqual(self.agent.player.contract("P1", "rail")[1], 100)
        self.assertEqual(table(self.session)["players"][1]["llm"]["errors"], 1)

    def test_lowering_ask_reopens_only_cheaper_quote(self):
        g = self.g
        g.owners[1] = 1
        plan = empty_plan(2, 1)
        for pct, expected in ((180, 108), (190, None), (180, None), (153, 92)):
            g.round += 1
            g.trade_count = 0
            plan, _, _ = apply_terms(plan, {"sell": {"P1": {"single": pct}}}, {"P1"})
            move = plan.trade(g, g.actor)
            if expected is None:
                self.assertIsNone(move)
                continue
            self.assertEqual(move["price"], expected)
            self.assertTrue(g.apply(move))
            self.assertTrue(g.apply({"type": "reject"}))
        self.assertEqual(market_view(g, plan)["market"]["P1"]["rejected"]["sell_lot"], 153)

    def test_raise_only_after_model_review(self):
        g = self.g
        g.round = 3
        g.owners[5] = 0
        self.agent.max_reviews = 3
        replies = [{"buy": {"P1": {"rail": k}}, "reason": "Проверяю цену"} for k in (160, 0)]
        with patch.object(self.agent.client, "ask", side_effect=replies) as ask:
            first = self.agent.choose_action(g)
            self.assertEqual(first["price"], BOARD[5].price)
            self.assertTrue(g.apply(first))
            self.assertTrue(g.apply({"type": "reject"}))
            self.assertIsNone(self.agent.player.trade(g, g.actor))
            g.trade_count = 0
            g.round = 4
            self.assertEqual(self.agent.trigger(g), "Торг за станцию")
            next_offer = self.agent.choose_action(g)
            self.assertEqual(next_offer["price"], 320)
            self.assertTrue(g.apply(next_offer))
            self.assertTrue(g.apply({"type": "reject"}))
            g.round, g.trade_count = 15, 0
            self.agent.choose_action(g)
            g.round = 45
            self.assertIsNone(self.agent.trigger(g))
            self.assertEqual(ask.call_count, 2)

    def test_invalid_or_unrelated_rules_never_change_bank_policy(self):
        plan = empty_plan(2, 1)
        new, _, skipped = apply_terms(plan, {
            "buy": {"P1": {"rail": 301, "finish": 100}},
            "sell": {"P1": {"single": 10}}, "reserve": 999,
        }, {"P1"})
        self.assertEqual(skipped["invalid"], 2)
        self.assertEqual(plan.plan, new.plan)
        self.assertEqual(plan.reserve, new.reserve)
        self.assertFalse(plan.contract("P1", "finish"))
        self.assertEqual(new.contract("P1", "finish")[1], 100)
        self.assertFalse(new.contract("P1", "rail"))
        with self.assertRaises(ValueError):
            apply_terms(plan, {"buy": {"P9": {"rail": 100}}}, {"P1"})
