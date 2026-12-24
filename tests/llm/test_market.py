"""Сверяем рыночные оценки с движком, без API."""
import json
import unittest

from bots.llm import agent
from bots.llm.economy import network_change, network_income
from bots.llm.market import resale_signals
from bots.llm.memory import Memory, clean_note
from bots.llm.state import menu, public_view, snapshot
from bots.llm.tools import run, schemas
from engine import BOARD, Game, Player


class GrowthTests(unittest.TestCase):
    def test_complete_even_if_no_cash_for_house_now(self):
        g = table()
        g.owners[24] = 0
        g.owners[21] = g.owners[23] = g.owners[5] = 1
        g.owners[6] = g.owners[8] = g.owners[9] = 1
        g.levels[6] = 1  # Даже соседние клетки этой группы уже нельзя заложить.
        g.active = 1
        g.players[1].cash = 501
        self.assertTrue(g.apply(dict(type="offer", lot=24, price=361)))
        s = snapshot(g)
        t = run("evaluate_trade", dict(price=361), s, menu(g), g.trade_history)
        self.assertFalse(t["buyer_can_build_in_group"])
        growth = t["street_growth"]
        self.assertEqual(growth["first_house_shortfall"], 10)
        self.assertEqual(growth["mortgage_elsewhere"], BOARD[5].mortgage)
        self.assertEqual(growth, agent.focus(s, menu(g))["accept"]["street_growth"])
        self.assertTrue(g.apply(dict(type="accept")))
        self.assertEqual(g.players[1].cash, growth["cash_after_redemption"])
        self.assertTrue(g.apply(dict(type="mortgage", lot=5)))
        self.assertTrue(g.apply(dict(type="build", lot=24)))
        g.players[1].cash += growth["cost_three_each"]
        for i in [21, 23] + [21, 23, 24] * 2:
            self.assertTrue(g.apply(dict(type="build", lot=i)))
        self.assertEqual(growth["rent_three_each"], {i:g.rent(i) for i in (21,23,24)})

    def test_no_double_interest_or_hypothetical_incomplete_street(self):
        from bots.llm.economy import street_growth
        g = table()
        g.owners[39] = 0
        self.assertIsNone(street_growth(snapshot(g), 1, 39, 200))
        g.owners[37] = 1
        g.mortgaged[39] = g.mortgaged[37] = True
        g.players[1].cash = 1000
        projection = street_growth(snapshot(g), 1, 39, 200)
        expected = 800 - sum(BOARD[j].mortgage + BOARD[j].interest for j in (37, 39))
        self.assertEqual(projection["cash_after_redemption"], expected)
        self.assertIsNone(street_growth(snapshot(g), 1, 5, 200))


class PriceMemoryTests(unittest.TestCase):
    def test_best_rejected_price_is_history_only(self):
        g = table()
        g.owners[13] = 1
        g.owners[11] = g.owners[14] = 0
        m = Memory("plan")
        for price in (200, 140, 200):
            self.assertTrue(g.apply(dict(type="offer", lot=13, price=price)))
            self.assertTrue(g.apply(dict(type="reject")))
            m.observe(g)
            g.round += 1
            g.sent_trades.clear()
            g.trade_count = 0
        row, = m.context(g, None)["declined"]
        self.assertEqual((row["price"], row["times"], row["partner"]), (200, 3, 1))
        self.assertEqual(menu(g)["offer"]["price_by_lot"][13][0], 1)
        g.mortgaged[13] = True
        self.assertNotIn("declined", m.context(g, None))
        g.mortgaged[13] = False
        g.owners[14] = 1
        self.assertNotIn("declined", m.context(g, None))
        g.owners[14] = 0
        self.assertNotIn("declined", Memory("off").context(g, None))
        self.assertTrue(g.apply(dict(type="offer", lot=13, price=150)))
        self.assertTrue(g.apply(dict(type="accept")))
        m.observe(g)
        self.assertFalse(m.declined)

    def test_selling_and_partners_are_separate(self):
        g = table()
        g.owners[15] = 0
        m = Memory("adaptive")
        for buyer, price in [(1, 200), (2, 250), (1, 195)]:
            self.assertTrue(g.apply(dict(type="sell", lot=15, buyer=buyer, price=price)))
            self.assertTrue(g.apply(dict(type="reject")))
            m.observe(g)
        rows = m.context(g, None)["declined"]
        self.assertEqual({row["partner"]: row["price"] for row in rows}, {1: 195, 2: 250})
        self.assertEqual({row["my_action"] for row in rows}, {"sell"})


def table():
    return Game([Player(i, f"hidden-{i}") for i in range(3)], record=False)


def view(g, m):
    state = snapshot(g)
    state["memory"] = m.context(g, None)
    if m.samples:
        state["_samples"] = tuple(m.samples.values())
    return state


def resale_position():
    g = table()
    g.owners[11] = 2
    g.active = 1
    assert g.apply(dict(type="offer", lot=11, price=295))
    assert g.apply(dict(type="reject"))
    g.active = 0
    g.trade_count = 0
    g.sent_trades.clear()
    g.round += 1
    assert g.apply(dict(type="offer", lot=11, price=140))
    assert g.apply(dict(type="counter", price=190))
    return g


class MarketTests(unittest.TestCase):
    def test_income_counts_payments_by_both_parties(self):
        g = table()
        g.owners[5], g.owners[15], g.owners[25] = 0, 1, 1
        s = snapshot(g)
        change = network_change(s, 15, 0)
        net = network_income(s, change)
        # У покупателя доход от двух соперников вырос на 2×75.
        # Ещё 75 он экономит на визитах к продавцу.
        self.assertEqual(net, dict(buyer=225, seller=-225))
        trade = run("evaluate_trade", dict(lot=15, price=300), s, menu(g), [])
        self.assertEqual(trade["capital_delta_with_these_visits"], dict(buyer=125, seller=-125))
        g.players[2].out = True
        self.assertEqual(network_income(snapshot(g), change), dict(buyer=150, seller=-150))

    def test_public_demand_is_available_after_it_leaves_short_summary(self):
        g = resale_position()
        m = Memory("plan")
        s = view(g, m)
        s["memory"].pop("past_bids", None)
        r = run("evaluate_trade", dict(price=190), s, menu(g), [])
        self.assertEqual(r["past_demand"][0]["profit_at_past_bid"], 105)

    def test_profile_separates_roles_and_last_plot(self):
        g = resale_position()
        self.assertTrue(g.apply(dict(type="reject")))
        g.owners[13] = g.owners[14] = 0
        self.assertTrue(g.apply(dict(type="offer", lot=11, price=215)))
        self.assertTrue(g.apply(dict(type="reject")))
        m = Memory("plan")
        s = view(g, m)
        facts = run("get_opponent_profile", dict(player_id=2, lot=11), s, menu(g), [])
        self.assertEqual(facts["responses"]["seller_other_plot"], dict(accept=0, reject=1, counter=1))
        self.assertEqual(facts["responses"]["seller_last_plot"]["reject"], 1)
        self.assertEqual(facts["recent"][0]["price"], 215)
        self.assertNotIn("_samples", public_view(s))
        self.assertNotIn("hidden-", json.dumps([public_view(s), facts]))
        self.assertNotIn("rng", json.dumps([public_view(s), facts]))
        g.trade_replies.clear()
        self.assertEqual(run("get_opponent_profile", dict(player_id=2, lot=11),
                             view(g, m), menu(g), []), facts)

    def test_no_profile_when_memory_disabled(self):
        g = resale_position()
        for mode in ("history", "off"):
            s = view(g, Memory(mode))
            self.assertNotIn("_samples", s)
            self.assertNotIn("get_opponent_profile", [x["function"]["name"] for x in schemas(s, menu(g))])

    def test_broker_counter_and_sale_match_real_balance(self):
        for reply in ("accept", "reject"):
            g = resale_position()
            mem = Memory("plan")
            s = view(g, mem)
            estimate = run("evaluate_trade", dict(price=190, resell_to=1, resell_price=295),
                           s, menu(g), g.trade_history)
            self.assertEqual(estimate["resale"]["if_accepted"]["profit"], 105)
            signal, = resale_signals(s, menu(g))
            self.assertEqual(signal["spread_at_old_bid"], 105)
            self.assertTrue(signal["sale_after_accept_possible_now"])
            self.assertTrue(g.apply(dict(type="accept")))
            signal, = resale_signals(view(g, mem), menu(g))
            self.assertTrue(signal["sale_possible_now"])
            self.assertEqual(signal["by"], 1)
            self.assertTrue(g.apply(dict(type="sell", lot=11, buyer=1, price=295)))
            self.assertTrue(g.apply(dict(type=reply)))
            scenario = estimate["resale"]["if_accepted" if reply == "accept" else "if_refused"]
            self.assertEqual(g.players[0].cash, scenario["cash"])
            self.assertEqual(g.owners[11], 1 if reply == "accept" else 0)

    def test_no_resale_outside_own_turn_or_without_attempts(self):
        for other_turn in (True, False):
            g = resale_position()
            if other_turn:
                g.active = 2
            else:
                g.trade_count += snapshot(g)["trades_left"]
            s = view(g, Memory("plan"))
            self.assertFalse(resale_signals(s, menu(g))[0]["sale_after_accept_possible_now"])
            with self.assertRaises(ValueError):
                run("evaluate_trade", dict(price=190, resell_to=1, resell_price=210), s, menu(g), [])

    def test_market_and_plan_track_changed_ownership(self):
        g = resale_position()
        g.owners[13] = g.owners[14] = 1
        m = Memory("plan")
        original = dict(objective="Доход", next_step="Продать", target_lots=[11],
                        alternative="Строить", reconsider_if="Нет спроса")
        note = clean_note({"plan": original}, "")
        m.remember(g, dict(type="accept"), note)
        s = view(g, m)
        facts = run("analyze_market", dict(lot=11), s, menu(g), [])
        self.assertEqual(facts["owner"], 2)
        buyer = next(p for p in facts["candidates"] if p["player"] == 1)
        self.assertEqual(buyer["missing_after"], [])
        self.assertEqual(buyer["rent_with_first_house"], BOARD[11].rents[1])
        self.assertEqual(facts["past_bids"][0]["bid"], 295)
        self.assertEqual(s["memory"]["plan"]["owners_now"], {11: 2})
        self.assertTrue(g.apply(dict(type="accept")))
        self.assertEqual(m.context(g, None)["plan"]["owners_now"], {11: 0})
        self.assertEqual(s["memory"]["plan"]["owners_now"], {11: 2})
        g.round += 4
        m.observe(g)
        self.assertIsNone(m.plan)

    def test_invalid_notes_leave_legal_decision_unchanged(self):
        for lots in ([True], [-1], [40], [0], [1]*5, "1"):
            plan = dict(objective="a", next_step="b", target_lots=lots, alternative="c", reconsider_if="d")
            report = {}
            decision = agent._answer(json.dumps(dict(plan=plan, action="roll")), {"roll": {}},
                                     None, ["plan"], report)
            self.assertEqual(decision, {"type": "roll"})
            self.assertEqual(report["note"], {})
        plan.update(target_lots=[1], objective="invalid-secret")
        self.assertEqual(clean_note({"plan": plan}, "invalid-secret"), {})

    def test_network_change_and_unavailable_targets(self):
        g = table()
        g.owners[5] = g.owners[15] = 1
        g.owners[25] = 2
        g.mortgaged[15] = True
        s = view(g, Memory("plan"))
        facts = run("analyze_market", dict(lot=25), s, menu(g), [])
        self.assertEqual(facts["owner_one_each_change"], -25)
        self.assertEqual(facts["candidates"][1]["one_each_gain"], 150)
        for lot in (-1, 0, 40, True):
            with self.assertRaises(ValueError):
                run("analyze_market", dict(lot=lot), s, menu(g), [])
        self.assertEqual(snapshot(g)["owners"], s["owners"])
