"""Смысл команды не зависит от её места в списке. Все ограничения задаёт движок."""

import json
import unittest
from copy import deepcopy

from engine import BOARD, GROUPS, Game, Player
from bots.llm.prompts import instructions
from bots.llm.state import menu, public_actions, public_view, resolve, snapshot
from bots.llm.tools import building_hint, cash_reserve, funding_sale, run, schemas, street_targets


class StateTests(unittest.TestCase):
    def setUp(self):
        self.game = Game([Player(0, "Alpha"), Player(1, "Beta")])

    def test_race_tracks_missing_lots_and_strongest_live_rival(self):
        g = Game([Player(i, str(i)) for i in range(4)])
        g.active = 1
        g.round = 5
        g.owners[16] = g.owners[18] = 1
        g.owners[37] = 0
        g.owners[11] = g.owners[14] = 2
        g.players[2].cash = 2000
        g.players[3].out = True
        g.players[3].cash = 10000
        g.owners[3] = 3
        s = snapshot(g)
        race = public_view(s)["race"]
        self.assertEqual(race["lead"], g.worth(g.actor) - g.worth(g.players[2]))
        self.assertEqual(race["rounds_after"], s["limit"] - 5)
        self.assertEqual(race["i_need"], [dict(lot=19, owner=-1, nominal=200, with_house=300)])
        self.assertEqual(race["rivals_need"], {0: [39], 2: [13]})
        g.owners[19] = 1
        self.assertNotIn("i_need", public_view(snapshot(g))["race"])

    def test_strategic_purchase_never_removed_by_cash_buffer(self):
        g = self.game
        g.phase = "buy"
        g.actor.pos = 11
        g.actor.cash = BOARD[11].price
        self.assertEqual(set(menu(g)), {"buy", "auction"})
        self.assertTrue(g.apply(resolve({"action": "buy"}, menu(g))))
        self.assertEqual(g.players[0].cash, 0)

    def test_all_legal_trade_candidates_and_price_bounds_with_mortgage(self):
        g = self.game
        g.owners[1] = 1
        g.mortgaged[1] = True
        g.actor.cash = 100
        opts = menu(g)
        self.assertIn("roll", opts)
        self.assertEqual(opts["offer"]["price_by_lot"][1], [1, 100 - BOARD[1].interest])
        for price in (0, 100, 10.5, "1", True):
            with self.assertRaises(ValueError):
                resolve(dict(action="offer", lot=1, price=price), opts)
        self.assertTrue(g.apply(resolve(dict(action="offer", lot=1, price=1), opts)))

    def test_trade_menu_respects_rejected_prices_this_turn(self):
        g = self.game
        g.owners[1], g.owners[3] = 1, 0
        self.assertTrue(g.apply(dict(type="offer", lot=1, price=50)))
        self.assertTrue(g.apply(dict(type="reject")))
        self.assertEqual(menu(g)["offer"]["price_by_lot"][1], [51, g.actor.cash])
        self.assertTrue(g.apply(dict(type="sell", lot=3, buyer=1, price=60)))
        self.assertTrue(g.apply(dict(type="reject")))
        self.assertEqual(menu(g)["sell"]["max_price_by_lot_then_buyer"][3][1], 59)

    def test_counter_and_reject(self):
        g = self.game
        g.owners[1] = 1
        g.actor.cash = 100
        self.assertTrue(g.apply(dict(type="offer", lot=1, price=50)))
        self.assertEqual(menu(g)["counter"]["price"], [51, 100])
        self.assertIn("reject", menu(g))
        self.assertEqual(public_view(snapshot(g))["trade"]["my_role"], "seller")
        self.assertTrue(g.apply(resolve(dict(action="counter", price=60), menu(g))))
        self.assertNotIn("counter", menu(g))
        self.assertEqual(public_view(snapshot(g))["trade"]["my_role"], "buyer")

    def test_build_options_include_decline(self):
        g = self.game
        for i in GROUPS[0]:
            g.owners[i] = 0
        options = menu(g)
        self.assertEqual(options["build"]["lots"], g.developable(g.actor))
        self.assertIn("roll", options)
        self.assertTrue(g.apply(resolve(dict(action="build", lot=3), options)))
        self.assertEqual(menu(g)["build"]["lots"], [1])
        with self.assertRaises(ValueError):
            resolve(dict(action="build", lot=3), menu(g))

    def test_jail_free_or_paid_exit_and_wait(self):
        g = self.game
        g.actor.jail = 3
        g.actor.tokens.append("chance")
        self.assertTrue({"roll", "release", "bail"} <= set(menu(g)))

    def test_snapshot_is_public_and_detached(self):
        g = self.game
        view = snapshot(g)
        for private in ("seed", "rng", "strategy", "events", "name"):
            self.assertNotIn(private, repr(view))
            self.assertNotIn(private, repr(public_view(view)))
        view["owners"][1] = 0
        view["players"][0]["cash"] = 0
        self.assertEqual(g.owners[1], -1)
        self.assertNotEqual(g.actor.cash, 0)

    def test_redeem_experiment_only_when_enabled(self):
        g = self.game
        g.owners[1] = 0
        g.mortgaged[1] = True
        self.assertNotIn("redeem", menu(g))
        self.assertIn("redeem", menu(g, llm_redeem=True))

    def test_order_does_not_change_action(self):
        g = self.game
        g.owners[1], g.owners[3] = 1, 0
        opts = menu(g)
        for ordering in (opts, dict(reversed(list(opts.items())))):
            for action in (dict(action="roll"), dict(action="offer", lot=1, price=65),
                           dict(action="sell", lot=3, buyer=1, price=90)):
                result = resolve(action, ordering)
                self.assertEqual(result["type"], action["action"])
                self.assertTrue(deepcopy(g).apply(result))
            for bad in (dict(id=0), dict(action="sell", lot=3, buyer=True, price=60),
                        dict(action="offer", lot=3, price=65), dict(action="roll", lot=0),
                        dict(action="sell", lot=3, buyer=0, price=50)):
                with self.assertRaises(ValueError):
                    resolve(bad, ordering)

    def test_buyer_specific_bounds(self):
        g = Game([Player(0, "A"), Player(1, "B", cash=50), Player(2, "C", cash=150)])
        g.owners[1] = 0
        for buyer in (0, 1, 3):
            with self.assertRaises(ValueError):
                resolve(dict(action="sell", buyer=buyer, lot=1, price=100), menu(g))
        self.assertTrue(g.apply(resolve(dict(action="sell", buyer=2, lot=1, price=100), menu(g))))

    def test_compact_board_preserves_economy(self):
        g = self.game
        g.owners[1] = g.owners[3] = 0
        g.levels[3] = 1
        v = json.loads(json.dumps(public_view(snapshot(g))))
        self.assertEqual(len(v["board"]) + len(v["special"]), len(BOARD))
        for row in v["board"]:
            data = dict(zip(v["columns"], row, strict=True))
            i = data["lot"]
            self.assertEqual(data["owner"], g.owners[i])
            self.assertEqual(data["rent"], g.rent(i))
            self.assertEqual(data["rents_0_to_5"], list(BOARD[i].rents))
            self.assertEqual(data["mortgage"], BOARD[i].mortgage)
            self.assertEqual(data["interest"], BOARD[i].interest)

    def test_nominal_is_distinct_from_the_budget_and_repeated_prices(self):
        g = self.game
        g.actor.cash = 1300
        g.owners[11] = 1
        g.owners[3] = 0
        view = public_actions(menu(g), snapshot(g))
        self.assertEqual(view["offer"], {"nominal_by_lot": {11: 140}})
        self.assertEqual(view["sell"], {"nominal_by_lot": {3: 60}, "buyers": [1]})
        g.apply(dict(type="offer", lot=11, price=140))
        g.apply(dict(type="reject"))
        g.apply(dict(type="sell", lot=3, buyer=1, price=120))
        g.apply(dict(type="reject"))
        view = public_actions(menu(g), snapshot(g))
        self.assertEqual(view["offer"], {
            "nominal_by_lot": {11: 140}, "previous_offer_by_lot": {11: 140},
        })
        self.assertEqual(view["sell"]["exceptions_lot_buyer_max"], [[3, 1, 119]])

    def test_repeated_offer_shows_only_real_exceptions_to_cash_limit(self):
        g = self.game
        g.actor.cash = 331
        g.owners[19] = g.owners[6] = 1
        g.mortgaged[6] = True
        self.assertTrue(g.apply(dict(type="offer", lot=19, price=200)))
        self.assertTrue(g.apply(dict(type="reject")))
        opts = menu(g)
        self.assertEqual(public_actions(opts, snapshot(g))["offer"], {
            "nominal_by_lot": {19: 200, 6: 100},
            "previous_offer_by_lot": {19: 200},
            "max_price_by_lot": {6: 331 - BOARD[6].interest},
        })
        self.assertIn("previous_offer_by_lot", instructions(snapshot(g), opts))
        self.assertEqual(opts["offer"]["price_by_lot"][19], [201, 331])
        with self.assertRaises(ValueError):
            resolve(dict(action="offer", lot=19, price=200), opts)
        self.assertEqual(resolve(dict(action="offer", lot=19, price=331), opts)["price"], 331)

    def test_examples_follow_phase_and_role(self):
        g = self.game
        g.owners[1] = 1
        g.apply(dict(type="offer", lot=1, price=65))
        seller = instructions(snapshot(g), menu(g))
        g.apply(dict(type="counter", price=100))
        buyer = instructions(snapshot(g), menu(g))
        self.assertIn("Ты продаёшь", seller)
        self.assertIn("Ты покупаешь", buyer)
        self.assertNotIn("Ты продаёшь", buyer)
        self.assertNotIn('{"id":', seller + buyer)
        self.assertIn("Монополию", seller)

    def test_style_is_included_in_instructions(self):
        g = self.game
        opts = menu(g)
        style = "Сначала собирай полные улицы и сохраняй резерв."
        prompt = instructions(snapshot(g), opts, style=style)
        self.assertIn(f"Стиль и стратегия игры: {style}", prompt)
        self.assertNotIn("Стиль и стратегия игры", instructions(snapshot(g), opts, style="  "))


class ToolTests(unittest.TestCase):
    def test_purchase_then_house_budget_matches_the_engine(self):
        g = Game([Player(0, "A"), Player(1, "B")])
        g.actor.cash = 530
        g.actor.pos = 19
        g.owners[16] = g.owners[18] = 0
        g.phase = "buy"
        g.doubles = 1
        facts = run("evaluate_purchase", {"price": 200}, snapshot(g), menu(g), [])
        self.assertTrue(g.apply(dict(type="buy")))
        self.assertTrue(g.apply(dict(type="build", lot=16)))
        self.assertEqual(facts["cash_after_first_house"], g.actor.cash)

    def test_trade_budget_accounts_for_immediate_redemption_once(self):
        g = Game([Player(0, "A"), Player(1, "B")])
        g.owners[16] = g.owners[18] = 0
        g.owners[19] = 1
        g.mortgaged[16] = g.mortgaged[19] = True
        s = snapshot(g)
        cost = sum(BOARD[i].mortgage + BOARD[i].interest for i in (16, 19))
        target, = public_view(s)["race"]["i_need"]
        self.assertEqual(target["with_house"], 200 + cost + 100)
        facts = run("evaluate_trade", dict(lot=19, price=180), s, menu(g), [])
        self.assertFalse(facts["buyer_can_build_in_group"])
        for action in (dict(type="offer", lot=19, price=180), dict(type="accept"),
                       dict(type="redeem", lot=19), dict(type="redeem", lot=16),
                       dict(type="build", lot=18)):
            self.assertTrue(g.apply(action))
        self.assertEqual(facts["buyer_cash_after_first_house"], g.actor.cash)

    def test_reserve_anticipates_expensive_street_two_rolls_away(self):
        g = Game([Player(0, "A"), Player(1, "B")])
        g.actor.pos = 11
        g.owners[26] = g.owners[27] = g.owners[29] = 1
        self.assertEqual(cash_reserve(snapshot(g)), 150)
        for lot in (26, 27, 29):
            g.levels[lot] = 4
        self.assertGreater(cash_reserve(snapshot(g)), 300)
        state = snapshot(g)
        state["round"] = state["limit"]
        self.assertEqual(cash_reserve(state), 150)

    def test_trade_budget_refusal_and_mortgage(self):
        g = Game([Player(0, "A"), Player(1, "B")])
        g.actor.pos = 11
        g.actor.cash = 400
        g.owners[1], g.owners[3] = 0, 1
        g.mortgaged[3] = True
        self.assertTrue(g.apply(dict(type="offer", lot=3, price=60)))
        self.assertTrue(g.apply(dict(type="reject")))
        s, opts = snapshot(g), menu(g)
        target, = street_targets(s, opts)
        self.assertEqual(target, dict(lot=3, suggested_bid=66, max_with_house=167))
        deal = run("evaluate_trade", dict(lot=3, price=167), s, opts, [])
        self.assertEqual(deal["buyer_free_after_house"], 0)
        self.assertEqual(s, snapshot(g))

    def test_funding_keeps_target_and_avoids_giving_a_monopoly(self):
        g = Game([Player(i, str(i)) for i in range(3)])
        g.actor.pos = 11
        g.actor.cash = 220
        g.owners[1], g.owners[3] = 0, 1
        g.owners[6], g.owners[8], g.owners[9] = 0, 1, 1
        s, opts = snapshot(g), menu(g)
        target, = street_targets(s, opts)
        self.assertEqual(target["shortfall"], 40)
        self.assertEqual(funding_sale(s, opts, target), dict(lot=6, buyer=2, price=100))
        s["trades_left"] = 1
        self.assertIsNone(funding_sale(s, opts, target))

    def test_house_hint_changes_with_opponent_position(self):
        g = Game([Player(0, "A"), Player(1, "B")])
        g.owners[16] = g.owners[18] = g.owners[19] = 0
        for pos, lot, gain in [(9, 16, 7), (12, 19, 8)]:
            g.players[1].pos = pos
            hint = building_hint(snapshot(g), menu(g))
            self.assertEqual((hint["lot"], hint["expected_gain"]), (lot, gain))

    def test_reserve_covers_common_losses_and_discounts_only_backed_rare_loss(self):
        g = Game([Player(0, "A"), Player(1, "B")])
        g.actor.pos = 11
        self.assertEqual(cash_reserve(snapshot(g)), 150)
        g.owners[37] = g.owners[39] = 1
        g.levels[37] = g.levels[39] = 3
        g.actor.pos = 27  # На №39 ведёт только 6+6.
        self.assertEqual(cash_reserve(snapshot(g)), 1400)
        g.owners[19] = 0
        self.assertEqual(cash_reserve(snapshot(g)), 1350)
        g.mortgaged[19] = True
        self.assertEqual(cash_reserve(snapshot(g)), 1400)
        g.mortgaged[19] = False
        g.owners[16] = g.owners[18] = 0
        self.assertEqual(cash_reserve(snapshot(g)), 1400)
        g.owners[16] = g.owners[18] = -1
        g.actor.pos = 32  # Сумма 7 выпадает в шести исходах.
        self.assertEqual(cash_reserve(snapshot(g)), 1400)

    def test_compare_buildings_uses_opponent_positions_without_prescribing_a_move(self):
        g = Game([Player(0, "A"), Player(1, "B")])
        g.owners[16] = g.owners[18] = g.owners[19] = 0
        for pos, counts in [(9, [6, 4, 3]), (12, [3, 5, 6])]:
            g.players[1].pos = pos
            s = snapshot(g)
            opts = menu(g)
            self.assertNotIn("hits_out_of_36", building_hint(s, opts))
            choices = run("compare_buildings", {}, s, opts, [])
            self.assertEqual([x["hits_out_of_36"][1] for x in choices], counts)
            self.assertEqual([x["rent_after"] for x in choices], [70, 70, 80])
            self.assertEqual(snapshot(g), s)

    def test_last_round_excludes_finished_and_bankrupt_players_and_counts_jail_doubles(self):
        g = Game([Player(i, str(i)) for i in range(4)])
        g.active = 1
        g.owners[16] = g.owners[18] = g.owners[19] = 1
        g.players[2].pos, g.players[2].jail = 10, 3
        g.players[3].out = True
        s = snapshot(g)
        s["round"] = s["limit"]
        choices = run("compare_buildings", {}, s, menu(g), [])
        self.assertEqual([x["hits_out_of_36"] for x in choices], [{2: 1}, {2: 1}, {2: 0}])
        self.assertNotIn("lot", building_hint(s, menu(g)))

    def test_minimum_bid_can_complete_a_street_without_taking_cash_risk(self):
        g = Game([Player(0, "A"), Player(1, "B")])
        g.actor.cash, g.actor.pos = 28, 19
        g.owners[16] = g.owners[18] = 0
        g.owners[24] = 1  # На следующем броске возможна рента 20.
        g.phase = "buy"
        self.assertTrue(g.apply({"type": "auction"}))
        self.assertTrue(g.apply({"type": "pass"}))
        s, opts = snapshot(g), menu(g)
        facts = run("evaluate_purchase", {"price": 28}, s, opts, [])
        self.assertEqual(snapshot(g), s)
        self.assertTrue(facts["completes_set"])
        self.assertEqual(facts["risk_before_bid"], 0)
        self.assertGreater(facts["next_roll_without_cards"]["insufficient_out_of_36"], 0)
        self.assertEqual(facts["minimum_bid"], dict(
            price=1, cash_after=27, capital_gain=199, insufficient_out_of_36=0, can_be_outbid=False,
        ))
        before = g.worth(g.actor)
        self.assertTrue(g.apply({"type": "bid", "amount": 1}))
        self.assertEqual(g.owners[19], 0)
        self.assertEqual(g.worth(g.players[0]) - before, 199)

    def test_minimum_bid_accounts_for_leader_and_dropped_bidders(self):
        g = Game([Player(i, str(i)) for i in range(3)])
        g.phase = "auction"
        g.auction = dict(lot=25, bid=28, leader=1, next=0, dropped=[False, False, True])
        for cash, can_raise in [(29, False), (30, True)]:
            g.players[1].cash = cash
            facts = run("evaluate_purchase", {"price": 80}, snapshot(g), menu(g), [])
            self.assertEqual(facts["minimum_bid"]["price"], 29)
            self.assertEqual(facts["minimum_bid"]["can_be_outbid"], can_raise)
            copy = deepcopy(g)
            self.assertTrue(copy.apply({"type": "bid", "amount": 29}))
            self.assertEqual(copy.phase == "auction", can_raise)

    def test_phase_specific_tools_and_risk(self):
        g = Game([Player(0, "A"), Player(1, "B")])
        g.phase = "buy"
        g.actor.pos = 3
        g.owners[1] = 1
        s, opts = snapshot(g), menu(g)
        self.assertEqual([x["function"]["name"] for x in schemas(s, opts)], ["evaluate_purchase"])
        fact = run("evaluate_purchase", {"price": BOARD[3].price}, s, opts, [])
        self.assertNotIn("minimum_bid", fact)
        self.assertNotIn("risk_before_bid", fact)
        self.assertEqual(fact["blocks_players"], [1])
        with self.assertRaises(ValueError):
            run("evaluate_purchase", {"price": 0}, s, opts, [])
        with self.assertRaises(ValueError):
            run("compare_buildings", {}, s, opts, [])
        self.assertTrue(g.apply({"type": "auction"}))
        s, opts = snapshot(g), menu(g)
        self.assertTrue(run("evaluate_purchase", {"price": 1}, s, opts, [])["completes_set"])
        with self.assertRaises(ValueError):
            run("evaluate_purchase", {"price": 9999}, s, opts, [])

    def test_properties_and_trade_estimates_match_game(self):
        for mortgage in (True, False):
            g = Game([Player(0, "A"), Player(1, "B")])
            g.owners[1], g.owners[3] = 0, 1
            g.mortgaged[3] = mortgage
            self.assertTrue(g.apply(dict(type="offer", lot=3, price=71)))
            initial = [g.worth(p) for p in g.players]
            s = snapshot(g)
            fact = run("evaluate_trade", {"price": 71}, s, menu(g), g.trade_history)
            self.assertEqual(s, snapshot(g))
            self.assertTrue(fact["buyer_completes_set"])
            self.assertEqual(fact["buyer_can_build_in_group"], not mortgage)
            self.assertTrue(g.apply({"type": "accept"}))
            if mortgage:
                self.assertTrue(g.apply({"type": "keep_mortgage"}))
            for p, role in zip(g.players, ["buyer", "seller"]):
                self.assertEqual(fact[role + "_cash"], p.cash)
                self.assertEqual(fact[role + "_capital_delta"], g.worth(p) - initial[p.id])

    def test_hint_protects_cash_and_never_uses_an_illegal_lot(self):
        g = Game([Player(0, "A"), Player(1, "B")])
        g.actor.pos = 11
        g.owners[1] = g.owners[3] = 0
        g.actor.cash = 199
        self.assertEqual(building_hint(snapshot(g), menu(g)), {"reserve": 150})
        g.actor.cash = 200
        self.assertEqual(building_hint(snapshot(g), menu(g))["cash_after"], 150)
        g.levels[3] = 1
        self.assertEqual(building_hint(snapshot(g), menu(g))["lot"], 1)

    def test_sale_and_building(self):
        g = Game([Player(0, "A"), Player(1, "B")])
        g.owners[1] = g.owners[3] = 0
        s, opts = snapshot(g), menu(g)
        self.assertEqual({x["function"]["name"] for x in schemas(s, opts)},
                         {"evaluate_trade", "compare_buildings"})
        f = run("evaluate_trade", dict(lot=3, player=1, price=95), s, opts, [])
        self.assertTrue(f["seller_loses_set"])
        self.assertEqual(f["buyer"], 1)
        costs = run("compare_buildings", {}, s, opts, [])
        self.assertEqual({o["lot"] for o in costs}, {1, 3})
        self.assertEqual(costs[1]["rent_gain"], 12)
        self.assertEqual(costs[1]["visits_to_pay_back"], 5)
        self.assertEqual(s, snapshot(g))


if __name__ == "__main__":
    unittest.main()
