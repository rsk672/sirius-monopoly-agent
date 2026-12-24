"""Сценарии с реальными ходами движка, без запросов к провайдеру."""
import json
import unittest
from unittest.mock import patch

from bots.bots import bot_step, BotConfig
from bots.llm import agent
from bots.llm.memory import Memory, opponent_cards
from bots.llm.prompts import focus
from bots.llm.state import menu, snapshot, public_actions
from bots.llm.tools import run
from engine import Game, Player


def table():
    g = Game([Player(i, f"secret{i}") for i in range(3)], record=False)
    g.owners[16], g.owners[18], g.owners[19] = 1, 2, 0
    g.actor.cash = 800
    return g


class MemoryTests(unittest.TestCase):
    def test_mortgage_history_matches_the_change_in_wealth(self):
        g = table()
        m = Memory("plan")
        for kind in ("mortgage", "redeem"):
            cash, capital = g.actor.cash, g.worth(g.actor)
            a = dict(type=kind, lot=19)
            m.record(g, a)
            self.assertTrue(g.apply(a))
            step = m.context(g, None)["recent"][-1]
            self.assertEqual(step["cash_delta"], g.actor.cash - cash)
            self.assertEqual(step["capital_delta"], g.worth(g.actor) - capital)
        self.assertEqual([x["type"] for x in m.recent], ["mortgage", "redeem"])
        self.assertIn("mortgage", menu(g))

    def test_recent_actions_do_not_leak_or_grow(self):
        g = table()
        m = Memory("history")
        other = Memory("off")
        for i in range(10):
            m.record(g, {"type": "roll"})
            other.record(g, {"type": "roll"})
        offer = {"type": "offer", "lot": 16, "price": 181}
        m.record(g, offer)
        self.assertTrue(g.apply(offer))
        self.assertTrue(g.apply({"type": "reject"}))
        observed = m.context(g, None)["recent"]
        self.assertEqual(len(observed), 6)
        self.assertEqual(observed[-1]["reply"], "reject")
        self.assertEqual(other.context(g, None), {})
        self.assertFalse(other.recent)

    def test_rejection_replaces_nominal_price_advice(self):
        g = table()
        g.owners[18] = 0
        self.assertTrue(g.apply(dict(type="offer", lot=16, price=210)))
        self.assertTrue(g.apply(dict(type="reject")))
        s = snapshot(g)
        s["memory"] = Memory("plan").context(g, None)
        advice = focus(s, public_actions(menu(g), s))
        self.assertEqual(advice["seller_history_for_last"][16]["reject"], 1)
        self.assertEqual(s["memory"]["opponents"][1]["my_last_offers"][16]["price"], 210)
        self.assertIn("roll", menu(g))
        self.assertIn(16, menu(g)["offer"]["price_by_lot"])

    def test_offer_counter_and_reject_are_different_quotes(self):
        g = table()
        g.owners[18] = 0
        self.assertTrue(g.apply(dict(type="offer", lot=16, price=180)))
        self.assertFalse(g.apply(dict(type="counter", price=160)))
        self.assertTrue(g.apply(dict(type="counter", price=234)))
        self.assertTrue(g.apply(dict(type="reject")))
        a, b = g.trade_replies
        self.assertEqual((a["id"], a["actor"], a["role"], a["price"], a["counter"]),
                         (1, 1, "seller", 180, 234))
        self.assertEqual((b["id"], b["actor"], b["role"], b["price"], b["reply"]),
                         (2, 0, "buyer", 234, "reject"))
        g.owners[18] = -1
        self.assertTrue(a["last"])
        self.assertTrue(b["last"])
        self.assertNotIn("secret", json.dumps(opponent_cards(g)))
        self.assertFalse(g.events)

    def test_sell_response_belongs_to_buyer(self):
        g = table()
        self.assertTrue(g.apply(dict(type="sell", lot=19, buyer=2, price=200)))
        self.assertTrue(g.apply(dict(type="accept")))
        self.assertEqual(opponent_cards(g)[2]["replies"][0]["role"], "buyer")
        self.assertFalse(g.trade_replies[0]["last"])

    def test_forecast_is_for_one_quote_only(self):
        g = table()
        m = Memory("plan")
        first = dict(type="offer", lot=16, price=180)
        note = dict(plan="Собрать улицу", prediction="accept", hypothesis="Согласен на номинал")
        m.remember(g, first, note)
        self.assertIsNone(m.observe(g))
        self.assertTrue(g.apply(first))
        self.assertTrue(g.apply(dict(type="reject")))
        self.assertTrue(g.apply(dict(type="offer", lot=16, price=270)))
        self.assertTrue(g.apply(dict(type="accept")))
        feedback = m.observe(g)
        self.assertEqual(feedback["actual"], "reject")
        self.assertFalse(feedback["correct"])
        self.assertFalse(m.beliefs)
        self.assertIsNone(m.observe(g))
        self.assertEqual(m.context(g, feedback)["plan"]["text"], note["plan"])
        g.round += 4
        m.observe(g)
        self.assertNotIn("plan", m.context(g, None))

    def test_modes_and_new_game(self):
        g = table()
        for mode in ("plan", "adaptive", "history", "off"):
            p = BotConfig("X", "llm", {"memory_mode": mode}).create(0, 17)
            m = p.strategy.memory
            m.remember(g, dict(type="offer", lot=16, price=180), dict(plan="Продать позже"))
            self.assertEqual(bool(m.plan), mode == "plan")
            self.assertEqual(bool(m.pending), mode in ("plan", "adaptive"))
            self.assertEqual(bool(m.context(g, None)), mode != "off")
            p.strategy.start_game(g, p)
            self.assertIsNone(p.strategy.memory.plan)
            self.assertIsNone(p.strategy.memory.pending)
        with self.assertRaises(ValueError):
            Memory("other")

    def test_card_deduplicates_and_is_bounded(self):
        g = table()
        for i in range(105):
            g.trade_count = 0
            g.sent_trades.clear()
            self.assertTrue(g.apply(dict(type="offer", lot=16, price=180)))
            self.assertTrue(g.apply(dict(type="reject")))
        self.assertEqual(len(g.trade_replies), 100)
        self.assertEqual([r["id"] for r in opponent_cards(g)[1]["replies"]], [105])

    def test_auction_fact_is_public(self):
        g = table()
        g.phase = "buy"
        g.actor.pos = 11
        for action in [dict(type="auction"), dict(type="bid", amount=100),
                       dict(type="pass"), dict(type="pass")]:
            self.assertTrue(g.apply(action))
        g.active = 0
        self.assertEqual(opponent_cards(g)[1]["last_auction"]["price"], 100)
        self.assertNotIn("rng", json.dumps(opponent_cards(g)))

    def test_chain_estimate_matches_accepted_purchases(self):
        g = table()
        args = dict(lot=16, price=270, next_lot=18, next_price=234)
        s, opts = snapshot(g), menu(g)
        chain = run("evaluate_trade", args, s, opts, [])["if_both_accept"]
        self.assertEqual(chain["cash_if_refused"], 530)
        self.assertEqual(chain["cash_with_house"], 196)
        self.assertEqual(chain["capital_delta"], -144)
        self.assertEqual(snapshot(g), s)
        for lot, price in [(16,270), (18,234)]:
            self.assertTrue(g.apply(dict(type="offer", lot=lot, price=price)))
            self.assertTrue(g.apply(dict(type="accept")))
        self.assertTrue(g.apply(dict(type="build", lot=19)))
        self.assertEqual(chain["cash_with_house"], g.actor.cash)
        self.assertEqual(chain["lead_after"], g.worth(g.actor)-max(map(g.worth, g.players[1:])))

    def test_chain_rejects_bad_prices_and_unavailable_lots(self):
        g = table()
        args = dict(lot=16, price=270)
        for extra in [dict(next_lot=16), dict(next_price=0), dict(next_price=999),
                      dict(next_lot=True), dict(next_lot=1)]:
            with self.assertRaises(ValueError):
                run("evaluate_trade", dict(**args, **extra), snapshot(g), menu(g), [])
        g.mortgaged[18] = True
        self.assertNotIn("pairs", public_actions(menu(g), snapshot(g))["offer"])
        g.mortgaged[18] = False
        g.trade_count = 2
        with self.assertRaises(ValueError):
            run("evaluate_trade", dict(**args, next_lot=18), snapshot(g), menu(g), [])

    def test_notes_do_not_change_legality_or_leak_tokens(self):
        opts = menu(table())
        report = {}
        note = dict(plan="key-value", prediction={"bogus": 1}, hypothesis="x"*200)
        reply = json.dumps(dict(action="offer", lot=16, price=180, **note))
        self.assertEqual(agent._answer(reply, opts, None, note, report, "key-value"),
                         dict(type="offer", lot=16, price=180))
        self.assertEqual(report["note"], {})

    @patch("bots.llm.openrouter.open_client")
    @patch("bots.llm.openrouter.chat")
    def test_note_round_trip_without_an_extra_call(self, chat, client):
        g = table()
        p = BotConfig("X", "llm", {"use_tools": False, "memory_mode": "plan"}).create(0, 42)
        g.players[0] = p
        bot = p.strategy
        bot.settings.update(OPENROUTER_API_KEY="test", OPENROUTER_MODEL="openai/gpt-oss-20b",
                            OPENROUTER_PROVIDER="groq")
        bot.decision_log.directory = None
        chat.side_effect = [
            {"content": json.dumps(dict(action="offer", lot=16, price=180, prediction="accept",
                                        hypothesis="Согласится на номинал", plan="Затем купить 18"))},
            {"content": '{"action":"roll","plan":"clear"}'},
        ]
        self.assertEqual(bot_step(g), dict(type="offer", lot=16, price=180))
        self.assertTrue(g.apply(dict(type="accept")))
        self.assertEqual(bot_step(g), dict(type="roll"))
        self.assertEqual(chat.call_count, 2)
        ctx = json.loads(chat.call_args.args[1][1]["content"])["state"]["memory"]
        self.assertTrue(ctx["last_reply"]["correct"])
        self.assertEqual(ctx["plan"]["text"], "Затем купить 18")
        self.assertEqual(ctx["opponents"]["1"]["hypothesis"]["event"], 1)
        self.assertIsNone(bot.memory.plan)
