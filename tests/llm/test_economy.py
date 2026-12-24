"""Проверки экономических расчётов на том же Game. Доступ к сети не нужен."""
import unittest
from copy import deepcopy

from engine import BOARD, Game, Player, STATIONS
from bots.llm.economy import accept_terms, direct_free, network
from bots.llm.prompts import focus, question
from bots.llm.memory import Memory
from bots.llm.state import menu, snapshot, public_view
from bots.llm.tools import run


def table():
    return Game([Player(i, str(i)) for i in range(3)], seed=101, record=False)


def estimate(game, **params):
    return run("evaluate_trade", params, snapshot(game), menu(game), game.trade_history)


class NetworkTests(unittest.TestCase):
    def test_income_matches_actual_rent_for_every_station_layout(self):
        # Лот может быть свободен, действовать или быть в залоге.
        from itertools import product
        g = table()
        for flags in product(range(3), repeat=len(STATIONS)):
            for flag, j in zip(flags, STATIONS):
                g.owners[j] = 0 if flag else -1
                g.mortgaged[j] = flag == 2
            data = network(snapshot(g), 0)
            self.assertEqual(data["one_each"], sum(g.rent(j) for j in STATIONS))
            self.assertEqual(data["active"], flags.count(1))

    def test_station_purchase_not_guaranteed_profit(self):
        g = table()
        for i in STATIONS[:3]:
            g.owners[i] = 0
        g.actor.pos = STATIONS[3]
        g.phase = "buy"
        trial = run("evaluate_purchase", dict(price=200), snapshot(g), menu(g), [])
        buyer = trial["network"]["buyer"]
        self.assertEqual(buyer["before"]["one_each"], 300)
        self.assertEqual(buyer["after"]["one_each"], 800)
        self.assertEqual(buyer["delta_one_each"], 500)
        self.assertTrue(g.apply(dict(type="buy")))
        self.assertEqual(sum(g.rent(j) for j in STATIONS), 800)

    def test_sale_changes_rates_on_both_sides(self):
        g = table()
        g.owners[5] = g.owners[15] = 0
        g.owners[25] = g.owners[35] = 2
        before = snapshot(g)
        scenarios = estimate(g, lot=15, price=240)["by_buyer"]
        self.assertEqual(scenarios[2]["network"]["buyer"]["delta_one_each"], 200)
        self.assertEqual(scenarios[1]["network"]["buyer"]["delta_one_each"], 25)
        self.assertEqual(scenarios[2]["network"]["seller"]["delta_one_each"], -75)
        self.assertEqual(before, snapshot(g))

    def test_previous_dice_do_not_determine_roll(self):
        g = table()
        g.dice = [2, 4]
        self.assertNotIn("dice", public_view(snapshot(g)))
        self.assertEqual(direct_free(snapshot(g))[6], 5)
        g.doubles = 2
        self.assertEqual(direct_free(snapshot(g))[6], 4)
        g.actor.jail = 2
        g.actor.pos = 10
        self.assertNotIn(15, direct_free(snapshot(g)))


class MarketTests(unittest.TestCase):
    def test_income_scenarios_compare_with_keeping_the_lot(self):
        for lot, owned in [(5, [15,25,35]), (12, [28]), (3, [1])]:
            g = table()
            g.owners[lot] = 1
            for other in owned:
                g.owners[other] = 0
            price = BOARD[lot].price + 31
            trial = estimate(g, lot=lot, price=price)["buyer_gap_vs_reject"]
            original = g.worth(g.players[0]) - g.worth(g.players[1])
            rent_before = g.rent(lot)
            self.assertTrue(g.apply(dict(type="offer", lot=lot, price=price)))
            self.assertTrue(g.apply(dict(type="accept")))
            delta = g.worth(g.players[0]) - g.worth(g.players[1]) - original
            self.assertEqual(trial["now"], delta)
            self.assertEqual(trial["buyer_lands"], delta + 2 * rent_before)
            self.assertEqual(trial["seller_lands"], delta + 2 * g.rent(lot))

    def test_offer_is_distinct_from_the_counter_quote(self):
        g = table()
        g.owners[5], g.owners[15], g.owners[25] = 0, 1, 1
        g.active = 1
        self.assertTrue(g.apply(dict(type="offer", lot=5, price=200)))
        s = snapshot(g)
        actual = focus(s, menu(g))
        self.assertEqual(actual["accept"]["capital_delta"], 0)
        self.assertEqual(actual["reject"]["owner_after"], g.actor.id)
        self.assertEqual(actual["reject"]["my_rent_if_buyer_lands"], 25)
        self.assertEqual(actual["reject"]["i_pay_if_i_land"], 0)
        self.assertEqual(actual["accept"]["owner_after"], 1)
        self.assertEqual(actual["accept"]["i_pay_if_i_land"], 100)
        self.assertEqual(actual["accept"]["my_gap_change_if_i_land"], -200)
        self.assertEqual(actual["accept"]["my_sites_with_sale_money"], [])
        self.assertIn("с 50 до 100", question(s, actual))
        counter = estimate(g, price=300)
        self.assertEqual(counter["priced_action"], "counter")
        self.assertEqual(counter["current_offer"], 200)
        self.assertEqual(counter["seller_capital_delta"], 100)
        before = g.worth(g.players[0])
        self.assertTrue(g.apply(dict(type="accept")))
        self.assertEqual(g.worth(g.players[0])-before, actual["accept"]["capital_delta"])
        self.assertEqual(g.players[0].cash, actual["accept"]["cash_after"])

    def test_sale_opens_real_build_sites_only(self):
        for cash, newly_affordable in [(20, [1,3]), (200, [])]:
            g = table()
            g.players[0].cash = cash
            for i in [1,3,5]:
                g.owners[i] = 0
            g.active = 1
            self.assertTrue(g.apply(dict(type="offer", lot=5, price=200)))
            s = snapshot(g)
            actual = accept_terms(s)
            self.assertEqual(actual["my_new_sites"], newly_affordable)
            self.assertTrue(g.apply(dict(type="accept")))
            self.assertEqual(g.developable(g.players[0]), actual["my_sites_with_sale_money"])

    def test_accept_mortgage_matches_cash_and_capital_for_both_roles(self):
        for incoming in (True, False):
            g = table()
            g.owners[5], g.mortgaged[5] = 1, True
            if incoming:
                self.assertTrue(g.apply(dict(type="offer", lot=5, price=125)))
            else:
                g.active = 1
                self.assertTrue(g.apply(dict(type="sell", lot=5, buyer=0, price=125)))
            p = g.actor
            before = g.worth(p)
            actual = accept_terms(snapshot(g))
            self.assertTrue(g.apply(dict(type="accept")))
            self.assertTrue(g.apply(dict(type="keep_mortgage")))
            self.assertEqual(p.cash, actual["cash_after"])
            self.assertEqual(g.worth(p)-before, actual["capital_delta"])

    def test_accepted_and_rejected_resale_match_engine(self):
        g = table()
        g.owners[5], g.owners[15], g.owners[25] = 1, 2, 2
        before = snapshot(g)
        result = estimate(g, lot=5, price=245, resell_to=2, resell_price=380)["resale"]
        self.assertEqual(before, snapshot(g))
        self.assertTrue(g.apply(dict(type="offer", lot=5, price=245)))
        self.assertTrue(g.apply(dict(type="accept")))
        self.assertTrue(g.apply(dict(type="sell", lot=5, buyer=2, price=380)))
        denied = deepcopy(g)
        self.assertTrue(denied.apply(dict(type="reject")))
        self.assertEqual(denied.players[0].cash, result["if_refused"]["cash"])
        self.assertEqual(denied.owners[5], 0)
        self.assertTrue(g.apply(dict(type="accept")))
        bought = result["if_accepted"]
        self.assertEqual(bought["capital_by_player"], {p.id:g.worth(p) for p in g.players})
        self.assertEqual(bought["profit"], 135)
        self.assertEqual(bought["buyer_network"]["after"]["one_each"], 300)

    def test_resale_missing_fields_and_unavailable_targets(self):
        g = table()
        g.owners[3] = 1
        g.owners[1] = 2
        params = dict(lot=3,price=80,resell_to=2,resell_price=150)
        res = estimate(g, **params)["resale"]["if_accepted"]
        self.assertTrue(res["buyer_can_build_in_group"])
        for update in (dict(resell_to=1), dict(resell_price=1700), dict(resell_price=0),
                       dict(resell_to=0), dict(next_price=20)):
            with self.assertRaises(ValueError):
                estimate(g, **(params | update))
        with self.assertRaises(ValueError):
            estimate(g, lot=3, price=80, resell_to=2)
        g.mortgaged[3] = True
        with self.assertRaises(ValueError):
            estimate(g, **params)
        g.mortgaged[3] = False
        g.trade_count = 2
        with self.assertRaises(ValueError):
            estimate(g, **params)

    def test_market_uses_public_bids_and_executed_prices(self):
        g = table()
        g.owners[5] = 1
        g.active = 2
        self.assertTrue(g.apply(dict(type="offer", lot=5, price=237)))
        self.assertTrue(g.apply(dict(type="counter", price=264)))
        self.assertTrue(g.apply(dict(type="reject")))
        g.active = 0
        m = Memory("plan")
        ctx = m.context(g,None)
        self.assertEqual(ctx["past_bids"][0]["buyer"], 2)
        s = snapshot(g)
        s["memory"] = ctx
        calc = run("evaluate_trade", dict(lot=5, price=250), s, menu(g), g.trade_history)
        demand = calc["past_demand"][0]
        self.assertEqual(demand["profit_at_past_bid"], -13)
        self.assertEqual(demand["cash_now"], g.players[2].cash)
        self.assertNotIn("resale", calc)
        self.assertNotIn("past_demand", estimate(g, lot=5, price=250))
        self.assertEqual(ctx["opponents"][1]["station_prices"], {"asked":264})
        self.assertTrue(g.apply(dict(type="offer", lot=5, price=244)))
        self.assertTrue(g.apply(dict(type="accept")))
        self.assertEqual(m.context(g,None)["opponents"][1]["station_prices"]["sold"],244)
        self.assertEqual(Memory("off").context(g,None), {})

    def test_refusal_exposes_another_decision_without_changing_the_menu(self):
        g = table()
        g.owners[5] = 1
        m = Memory("plan")
        offer = dict(type="offer", lot=5, price=183)
        m.remember(g, offer, {"prediction":"accept"})
        m.record(g, offer)
        self.assertTrue(g.apply(offer))
        self.assertTrue(g.apply(dict(type="reject")))
        before = menu(g)
        s = snapshot(g)
        s["memory"] = m.context(g, m.observe(g))
        from bots.llm.state import public_actions
        q = question(s, focus(s, public_actions(before, s)))
        self.assertIn("отверг твою цену 183", q)
        self.assertIn("200 к капиталу", q)
        from bots.llm.prompts import final_check
        calc = estimate(g, lot=5, price=190)
        hint = final_check(s, [{"tool":"evaluate_trade", "result":calc}])
        self.assertIn("на +10", hint)
        self.assertIn("продавца на -10", hint)
        self.assertEqual(before, menu(g))
        self.assertIn("roll", before)
        self.assertEqual(before["offer"]["price_by_lot"][5][0], 184)
