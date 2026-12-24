"""Долгосрочный приоритет, реальные сделки и повтор ответа без сети."""
import json
import unittest
from unittest.mock import patch

from bots.bots import BotConfig, bot_step
from bots.llm import agent
from bots.llm.memory import Memory, clean_note
from bots.llm.prompts import focus, investment_question, negotiation_review
from bots.llm.strategy import TARGETS
from bots.llm.state import menu, snapshot, public_actions, public_view
from tests.llm.test_memory import table


STREET = dict(target="16+18+19", thesis="Получить полную группу и строить, пока хватает денег.")
NETWORK = dict(target="5+15+25+35", thesis="Продавцы улицы отказали, теперь доступны станции.")


class StrategyTests(unittest.TestCase):
    def setUp(self):
        self.game = table()
        self.memory = Memory("strategy")

    def view(self):
        return self.memory.context(self.game, None)["strategy"]

    def test_board_and_owner_summary_use_the_same_target(self):
        state = snapshot(self.game)
        groups = focus(state, public_actions(menu(self.game), state))["groups"]
        self.assertNotIn("capital", groups)
        self.assertEqual(set(groups), set(TARGETS) - {"capital"})
        for lot, _, target, owner, *_ in public_view(state)["board"]:
            self.assertIn(lot, TARGETS[target])
            self.assertIn(lot, groups[target][owner])

    def test_review_uses_only_relevant_responses_and_keeps_actions(self):
        g, m = self.game, self.memory
        g.owners[18] = 0
        for price in (210, 230):
            offer = dict(type="offer", lot=16, price=price)
            m.remember(g, offer, STREET)
            self.assertTrue(g.apply(offer))
            self.assertTrue(g.apply(dict(type="reject")))
            m.observe(g)
        before = menu(g)
        state = dict(snapshot(g), memory=m.context(g, None))
        question = negotiation_review(state)
        self.assertIn("№16", question)
        self.assertIn("до 230", question)
        self.assertIn("last_plot", question)
        self.assertEqual(menu(g), before)
        self.assertIn(16, before["offer"]["price_by_lot"])
        self.assertEqual(negotiation_review(dict(state, phase="buy")), "")
        self.assertEqual(negotiation_review(snapshot(g)), "")
        g.owners[16] = 2
        self.assertEqual(negotiation_review(dict(snapshot(g), memory=m.context(g, None))), "")

    def test_sent_offer_is_not_a_purchase(self):
        g, m = self.game, self.memory
        offer = dict(type="offer", lot=16, price=210)
        m.remember(g, offer, STREET)
        first = self.view()
        self.assertEqual(first["now"]["mine_in_group"], [19])
        self.assertEqual(first["missing_owner"], {16: 1, 18: 2})
        self.assertTrue(g.apply(offer))
        self.assertTrue(g.apply(dict(type="reject")))
        m.observe(g)
        self.assertEqual(self.view()["last_responses"][-1]["reply"], "reject")
        self.assertEqual(self.view()["now"]["mine_in_group"], [19])
        self.assertEqual(m.context(g, None)["declined"][0]["price"], 210)
        self.assertTrue(g.apply(dict(type="offer", lot=16, price=230)))
        self.assertTrue(g.apply(dict(type="accept")))
        self.assertEqual(self.view()["now"]["mine_in_group"], [16, 19])
        self.assertEqual(self.view()["missing_owner"], {18: 2})
        self.assertEqual(first["now"]["mine_in_group"], [19])

    def test_progress_tracks_build_and_mortgage(self):
        g, m = self.game, self.memory
        m.remember(g, dict(type="roll"), STREET)
        g.owners[16] = g.owners[18] = 0
        g.mortgaged[16] = True
        self.assertTrue(self.view()["complete"])
        self.assertFalse(self.view()["all_active"])
        self.assertFalse(self.view()["can_build_now"])
        self.assertTrue(g.apply(dict(type="redeem", lot=16)))
        self.assertTrue(self.view()["all_active"])
        self.assertEqual(self.view()["can_build_now"], menu(g)["build"]["lots"])
        self.assertTrue(g.apply(dict(type="build", lot=18)))
        self.assertEqual(self.view()["now"]["levels_in_group"], 1)
        self.assertNotIn(18, self.view()["can_build_now"])
        self.assertEqual(self.view()["start"]["levels_in_group"], 0)

    def test_capital_does_not_hide_assets(self):
        g, m = self.game, self.memory
        m.remember(g, dict(type="roll"), dict(target="capital", thesis="Сохранить отрыв."))
        g.owners[25] = 0
        self.assertEqual(self.view()["now"]["my_lots"], [19, 25])
        self.assertNotIn("mine_in_group", self.view()["now"])
        self.assertNotIn("complete", self.view())
        g.phase, g.actor.pos = "buy", 5
        self.assertEqual(self.view()["current_lot"], 5)

    def test_completed_network_and_build_outside_the_target(self):
        g, m = self.game, self.memory
        m.remember(g, dict(type="roll"), NETWORK)
        s = dict(snapshot(g), memory=m.context(g, None))
        self.assertEqual(investment_question(s, menu(g)), "")
        for i in (5, 15, 25, 35, 16, 18):
            g.owners[i] = 0
        s = dict(snapshot(g), memory=m.context(g, None))
        self.assertTrue(self.view()["all_active"])
        self.assertFalse(self.view()["can_build_now"])
        question = investment_question(s, menu(g))
        self.assertIn("5+15+25+35", question)
        self.assertIn("№16", question)
        old_rent = g.rent(16)
        self.assertTrue(g.apply(dict(type="build", lot=16)))
        self.assertIn(f"{old_rent} → {g.rent(16)}", question)
        self.assertIn(f"остаток {g.actor.cash}", question)
        self.assertEqual(self.view()["target"], NETWORK["target"])

    def test_review_is_explicit_and_never_resets_on_timeout(self):
        g, m = self.game, self.memory
        action = dict(type="roll")
        m.remember(g, action, STREET)
        since = g.round
        self.assertFalse(self.view()["review"])
        m.remember(g, action, NETWORK)
        self.assertEqual(self.view()["target"], STREET["target"])
        g.round += 8
        m.observe(g)
        self.assertTrue(self.view()["review"])
        for note in ({}, dict(target="keep")):
            m.remember(g, action, note)
            self.assertEqual(self.view()["since"], since)
        g.round += 1
        m.remember(g, action, NETWORK)
        self.assertEqual(self.view()["target"], NETWORK["target"])
        self.assertEqual(self.view()["since"], g.round)
        self.assertEqual(self.view()["now"]["my_lots"], [19])
        self.assertEqual(self.view()["now"]["mine_in_group"], [])

    def test_bad_notes_are_ignored(self):
        for note in (dict(STREET, target=[16]), dict(STREET, thesis="key-value"),
                     dict(STREET, target="99"), dict(STREET, thesis="x" * 170)):
            self.assertEqual(clean_note(note, "key-value"), {})
        self.assertEqual(clean_note(STREET, ""), STREET)
        self.assertEqual(clean_note(dict(target="keep", thesis="ignored"), ""), dict(target="keep"))

    def test_short_retry_retains_the_facts(self):
        g, m = self.game, self.memory
        m.remember(g, dict(type="roll"), STREET)
        state = public_view(dict(snapshot(g), memory=m.context(g, None)))
        messages = agent._short_retry(dict(state=state, actions={}), menu(g),
                                      {"repair_reason": "JSON"}, [])
        saved = json.loads(messages[1]["content"])["state"]["memory"]["strategy"]
        self.assertEqual(saved["target"], STREET["target"])
        self.assertEqual(saved["missing_owner"], {"16": 1, "18": 2})

    @patch("bots.llm.openrouter.open_client")
    @patch("bots.llm.openrouter.chat")
    def test_one_call_and_no_restriction_on_off_target_move(self, chat, client):
        g = self.game
        p = BotConfig("X", "llm", {"use_tools": False}).create(0, 42)
        self.assertEqual(p.strategy.memory.mode, "strategy")
        g.players[0] = p
        bot = p.strategy
        bot.settings.update(OPENROUTER_API_KEY="test", OPENROUTER_MODEL="google/gemma-4-26b-a4b-it",
                            OPENROUTER_PROVIDER="darkbloom/int4")
        bot.decision_log.directory = None
        chat.side_effect = [
            {"content": json.dumps(dict(action="offer", lot=16, price=195, **NETWORK))},
            {"content": '{"action":"roll"}'},
        ]
        self.assertEqual(bot_step(g), dict(type="offer", lot=16, price=195))
        self.assertTrue(g.apply(dict(type="accept")))
        self.assertEqual(bot_step(g), dict(type="roll"))
        self.assertEqual(chat.call_count, 2)
        first, second = chat.call_args_list
        spec = first.kwargs["response_schema"]["properties"]["target"]
        self.assertNotIn("keep", spec["enum"])
        self.assertNotIn("target", second.kwargs["response_schema"]["properties"])
        view = json.loads(second.args[1][1]["content"])["state"]["memory"]["strategy"]
        self.assertEqual(view["target"], NETWORK["target"])
        self.assertEqual(view["now"]["my_lots"], [16, 19])
        bot.start_game(g, p)
        self.assertNotIn("target", bot.memory.context(g, None)["strategy"])
