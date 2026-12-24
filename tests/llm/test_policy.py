"""Короткие переговоры и формат решений. Никаких запросов к провайдерам."""

import json
import unittest
from unittest.mock import patch

from bots.llm import agent
from bots.llm.llm_bot import LLMBot
from bots.llm.prompts import focus
from bots.llm.memory import Memory
from bots.llm.tools import purchase_margin
from bots.llm.state import menu, public_actions, snapshot
from engine import Game, Player


def table():
    return Game([Player(i, str(i)) for i in range(3)], record=False)


def next_round(g):
    for _ in g.players:
        g._advance()


class AgentPolicyTests(unittest.TestCase):
    def setUp(self):
        config = dict(agent.DEFAULTS, LLM_LOG_DIR="off", OPENROUTER_API_KEY="test")
        with patch.object(agent, "settings", return_value=config):
            self.bot = LLMBot(use_tools=True)
        self.mock_decide = patch.object(agent, "decide")
        self.model = self.mock_decide.start()
        self.addCleanup(self.mock_decide.stop)
        self.model.return_value = {"type": "reject"}

    def ask(self, g, price=60):
        self.assertTrue(g.apply(dict(type="offer", lot=3, price=price)))
        action = self.bot.choose_action(g)
        self.assertTrue(g.apply(action))
        return action

    def seller_table(self):
        g = table()
        g.owners[1], g.owners[3] = 0, 1
        return g

    def test_repeated_incoming_offers_always_reach_the_model(self):
        g = self.seller_table()
        for i in range(5):
            self.assertEqual(self.ask(g), {"type": "reject"})
            self.assertEqual(self.model.call_count, i + 1)
            next_round(g)
        self.assertEqual(self.bot.local_decisions, 0)

    def test_incoming_without_possible_counter_still_has_two_choices(self):
        g = self.seller_table()
        g.actor.cash = 60
        self.ask(g)
        self.assertEqual(set(self.model.call_args.args[1]), {"accept", "reject"})

    def test_exact_repeat_is_one_observation_and_stays_legal(self):
        g = self.seller_table()
        for price in (60, 60, 90):
            self.ask(g, price)
            next_round(g)
        m = Memory("plan")
        first = m.context(g, None)
        self.assertEqual(first, m.context(g, None))
        seller = first["opponents"][1]
        self.assertEqual(seller["last_plot"], dict(lots=1, accept=0, reject=2, counter=0,
                                                  max_rejected_pct_nominal=150))
        self.assertEqual(seller["my_last_offers"][3]["price"], 90)
        self.assertEqual(menu(g)["offer"]["price_by_lot"][3][0], 1)

    def test_market_memory_outlives_engine_window_but_not_game(self):
        g = self.seller_table()
        self.ask(g)
        next_round(g)
        self.bot.memory.observe(g)
        g.trade_replies.clear()
        info = self.bot.memory.context(g, None)
        self.assertEqual(info["opponents"][1]["last_plot"]["reject"], 1)
        self.bot.start_game(g, g.actor)
        self.assertNotIn("opponents", self.bot.memory.context(g, None))

    def test_normal_sale_and_completion_are_distinct(self):
        g = self.seller_table()
        self.ask(g)
        next_round(g)
        g.owners[1] = 2
        self.ask(g)
        next_round(g)
        card = Memory("history").context(g, None)["opponents"][1]
        self.assertEqual(card["other_plot"]["reject"], 1)
        self.assertEqual(card["last_plot"]["reject"], 1)

    def test_mortgaged_sale_visible_but_excluded_from_comparison(self):
        g = self.seller_table()
        g.mortgaged[3] = True
        self.ask(g)
        next_round(g)
        card = Memory("plan").context(g, None)["opponents"][1]
        self.assertNotIn("last_plot", card)
        self.assertEqual(card["my_last_offers"][3]["reply"], "reject")

    def test_counter_is_distinct_from_rejection(self):
        g = self.seller_table()
        self.model.return_value = {"type": "counter", "price": 120}
        self.ask(g)
        self.assertTrue(g.apply({"type": "reject"}))
        next_round(g)
        card = Memory("plan").context(g, None)["opponents"][1]
        self.assertEqual(card["last_plot"]["counter"], 1)
        self.assertEqual(card["last_plot"]["reject"], 0)
        self.assertEqual(card["my_last_offers"][3]["counter"], 120)

    def test_reply_schema_and_legal_counter(self):
        g = self.seller_table()
        self.assertTrue(g.apply(dict(type="offer", lot=3, price=60)))
        self.mock_decide.stop()
        config = self.bot.settings
        config.update(OPENROUTER_PROVIDER="deepinfra/bf16", OPENROUTER_MODEL="openai/gpt-oss-120b")
        with patch.object(agent.openrouter, "open_client"), patch.object(agent.openrouter, "chat") as chat:
            chat.return_value = {"content": '{"move":{"action":"counter","price":95}}'}
            choice = agent.decide(snapshot(g), menu(g), [], config, False, 1, {"requests": 0})
            self.assertEqual(choice, {"type": "counter", "price": 95})
            payload = json.loads(chat.call_args.args[1][1]["content"])
            self.assertIn("accept", payload["actions"])
            self.assertEqual(payload["actions"]["counter"]["price"][0], 61)

    def test_typed_actions_use_only_their_fields(self):
        g = self.seller_table()
        actions = menu(g)
        schema = agent._decision_schema(actions)
        variants = schema["properties"]["move"]["anyOf"]
        offer = next(v for v in variants if v["properties"]["action"]["enum"] == ["offer"])
        self.assertEqual(set(offer["required"]), {"action", "lot", "price"})
        self.assertEqual(offer["properties"]["lot"]["enum"], [3])
        with self.assertRaises(agent.ModelError):
            agent._answer('{"move":{"action":"offer","lot":1,"price":90}}', actions, schema)

    def test_final_round_premium_matches_actual_transfer(self):
        g = table()
        g.owners[16], g.owners[18], g.owners[19] = 1, 2, 0
        g.players[0].cash = 1020
        g.players[1].cash = g.players[2].cash = 1000
        s = snapshot(g)
        s["round"] = s["limit"]
        s["memory"] = {"opponents": {
            1: {"replies": [dict(role="seller", last=False, price=210, nominal=140, reply="accept")]},
            2: {"replies": [dict(role="seller", last=True, price=100, nominal=100, reply="accept")]},
        }}
        prompt = focus(s, public_actions(menu(g), s))
        self.assertEqual(prompt["rounds_after"], 0)
        self.assertEqual(purchase_margin(s, [(16, 270)]), (-90, -140))
        self.assertTrue(g.apply(dict(type="offer", lot=16, price=270)))
        self.assertTrue(g.apply(dict(type="accept")))
        self.assertEqual(g.worth(g.actor) - g.worth(g.players[1]), -140)

    def test_pair_has_both_sellers_but_no_prescribed_price(self):
        g = table()
        g.owners[16], g.owners[18], g.owners[19] = 1, 2, 0
        pair, = public_actions(menu(g), snapshot(g))["offer"]["pairs"]
        self.assertEqual(pair["lots"], [16, 18])
        self.assertEqual(pair["sellers"], [1, 2])
        self.assertEqual(set(pair), {"lots", "sellers", "with_house_at_nominal"})
