import io
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from bots.bots import BotConfig, bot_step, prepare_bots
from engine import BOARD, Game, Player


def response(**reply):
    data = {"choices": [{"message": {"content": json.dumps(reply)}}]}
    return io.BytesIO(json.dumps(data).encode())


class StrategyTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, OPENROUTER_API_KEY="test-key",
                                     OPENROUTER_MAX_REQUESTS="100", clear=True))
        self.enterContext(patch("bots.llm.agent.ENV_FILE", Path(self.enterContext(TemporaryDirectory())) / ".env"))
        self.http = self.enterContext(patch("bots.llm.agent.urlopen"))
        self.human = Player(0, "HiddenName")
        self.bot = BotConfig("LLM", "llm", {"local_reserve": 75, "use_tools": True}).create(1, 42)
        self.game = Game([self.human, self.bot])
        self.strategy = self.bot.strategy
        prepare_bots(self.game)

    def view(self):
        payload = json.loads(self.http.call_args.args[0].data)
        self.assertNotIn("tools", payload)
        content = payload["messages"][1]["content"]
        for hidden in ("HiddenName", "test-key", "seed", "rng", "strategy"):
            self.assertNotIn(hidden, content)
        return json.loads(content)

    def auction(self):
        self.game.active = 0
        self.game.phase = "buy"
        self.human.pos = 11
        self.assertTrue(self.game.apply({"type": "auction"}))

    def test_ceiling_once_per_auction_including_zero(self):
        self.http.side_effect = [response(max_bid=3), response(max_bid=0)]
        self.auction()
        self.assertEqual(bot_step(self.game), {"type": "bid", "amount": 1})
        self.assertEqual(self.view()["lot"], 11)
        self.assertIn("3 $", self.strategy.last_diagnostic["decision"])
        self.assertTrue(self.game.apply({"type": "bid", "amount": 2}))
        self.assertEqual(bot_step(self.game), {"type": "bid", "amount": 3})
        self.assertTrue(self.game.apply({"type": "bid", "amount": 4}))
        self.assertEqual(bot_step(self.game), {"type": "pass"})
        self.http.assert_called_once()
        self.game.owners[11] = -1
        self.auction()
        self.assertEqual(bot_step(self.game), {"type": "pass"})
        self.assertEqual(self.strategy.requests_used, 2)

    def test_bad_bid_uses_local_bot_for_whole_auction(self):
        self.http.return_value = response(max_bid=self.bot.cash + 1)
        self.auction()
        with self.assertLogs("monopoly.llm", "ERROR"):
            self.assertEqual(bot_step(self.game)["type"], "bid")
        self.assertTrue(self.game.apply({"type": "bid", "amount": 10}))
        self.assertEqual(bot_step(self.game)["type"], "bid")
        self.http.assert_called_once()

    def test_model_proposes_buy_then_accepts_counter_without_repeated_offer(self):
        game = self.game
        game.active = self.bot.id
        game.owners[1], game.owners[3] = 0, 1
        self.http.side_effect = [response(choice=1, price=90), response(choice=0)]
        self.assertEqual(bot_step(game), {"type": "offer", "lot": 1, "price": 90})
        self.assertEqual(self.view()["options"]["1"]["type"], "offer")
        self.assertTrue(game.apply({"type": "counter", "price": 110}))
        self.assertEqual(bot_step(game), {"type": "accept"})
        self.assertEqual(self.view()["trade"]["buyer"], self.bot.id)
        self.assertEqual(game.owners[1], self.bot.id)
        self.assertEqual(self.http.call_count, 2)

    def test_model_proposes_sale_and_skips_duplicate_after_rejection(self):
        game = self.game
        game.active = self.bot.id
        game.owners[1], game.owners[3] = 0, 1
        self.http.return_value = response(choice=2, price=250)
        self.assertEqual(bot_step(game), {"type": "sell", "buyer": 0, "lot": 3, "price": 250})
        self.assertTrue(game.apply({"type": "reject"}))
        self.assertEqual(self.bot.choose_action(game), {"type": "roll"})
        game.round += 1
        self.assertEqual(self.bot.choose_action(game), {"type": "roll"})
        self.http.assert_called_once()

    def test_reply_limits_price_by_buyers_cash_and_mortgage(self):
        self.human.cash = 90
        self.game.owners[1] = self.bot.id
        self.game.mortgaged[1] = True
        self.assertTrue(self.game.apply({"type": "offer", "price": 45, "lot": 1}))
        self.http.return_value = response(choice=2, price=80)
        self.assertEqual(bot_step(self.game), {"type": "counter", "price": 80})
        self.assertEqual(self.view()["options"]["2"]["price_range"], [46, 90 - BOARD[1].interest])

    def test_groq_trade_has_integer_fields_and_zero_does_not_reach_engine(self):
        os.environ.update(OPENROUTER_MODEL="openai/gpt-oss-20b", OPENROUTER_PROVIDER="groq")
        self.game.owners[1] = self.bot.id
        self.assertTrue(self.game.apply({"type": "offer", "lot": 1, "price": 70}))
        self.http.return_value = response(choice=1, price=0)
        self.assertEqual(bot_step(self.game), {"type": "reject"})
        payload = json.loads(self.http.call_args.args[0].data)
        schema = payload["response_format"]["json_schema"]["schema"]
        self.assertEqual(schema["required"], ["choice", "price"])
        self.assertEqual(schema["properties"], {"choice": {"type": "integer"}, "price": {"type": "integer"}})
        self.assertEqual(self.strategy.failed_requests, 0)
        self.http.assert_called_once()

    def test_fractional_price_does_not_change_the_deal(self):
        self.game.owners[1] = self.bot.id
        self.assertTrue(self.game.apply({"type": "offer", "lot": 1, "price": 70}))
        self.http.return_value = response(choice=2, price=120.5)
        with self.assertLogs("monopoly.llm", "ERROR"):
            self.assertEqual(bot_step(self.game), {"type": "counter", "price": 90})
        self.assertIs(type(self.game.trade["price"]), int)
        self.assertIn("целым числом", self.strategy.last_diagnostic["error"])
        self.http.assert_called_once()

    def test_fractional_bid_is_not_used(self):
        self.http.return_value = response(max_bid=0.5)
        self.auction()
        with self.assertLogs("monopoly.llm", "ERROR"):
            self.assertEqual(bot_step(self.game), {"type": "bid", "amount": 1})
        self.assertIn("целым числом", self.strategy.last_diagnostic["error"])
        self.http.assert_called_once()

    def test_invalid_counter_falls_back_to_legal_price(self):
        self.human.cash = 55
        self.game.owners[1] = self.bot.id
        self.assertTrue(self.game.apply({"type": "offer", "price": 40, "lot": 1}))
        self.http.return_value = response(choice=2, price=56)
        with self.assertLogs("monopoly.llm", "ERROR"):
            self.assertEqual(bot_step(self.game), {"type": "counter", "price": 55})
        self.assertEqual(self.strategy.fallback_count, 1)

    def test_district_choice_and_local_followup(self):
        game = self.game
        game.active = self.bot.id
        for lot in (1, 3, 37, 39):
            game.owners[lot] = self.bot.id
        self.http.return_value = response(choice=1)
        self.assertEqual(bot_step(game), {"type": "build", "lot": 1})
        self.assertGreater(self.view()["options"]["1"]["next_rent"], game.rent(3))
        self.assertEqual(bot_step(game), {"type": "build", "lot": 3})
        self.http.assert_called_once()

    def test_mortgage_choice_and_forced_liquidation(self):
        game = self.game
        game.active = self.bot.id
        self.bot.cash = 0
        game.owners[1] = game.owners[3] = self.bot.id
        game._pay(self.bot, 50, reason="tax")
        game._advance()
        self.http.return_value = response(choice=1)
        self.assertEqual(bot_step(game), {"type": "mortgage", "lot": 3})
        self.assertEqual(self.view()["shortfall"], 50)
        self.assertEqual(bot_step(game), {"type": "mortgage", "lot": 1})
        self.http.assert_called_once()

    def test_mortgaged_trade_and_redemption(self):
        game = self.game
        game.owners[1] = 0
        game.mortgaged[1] = True
        self.assertTrue(game.apply({"type": "sell", "lot": 1, "buyer": 1, "price": 20}))
        self.http.side_effect = [response(choice=0), response(choice=1)]
        self.assertEqual(bot_step(game), {"type": "accept"})
        self.assertEqual(bot_step(game), {"type": "redeem", "lot": 1})
        self.assertFalse(game.mortgaged[1])
        self.assertEqual(self.view()["phase"], "transfer")

    def test_review_once_at_round_ten_keeps_local_instance_on_error_and_success(self):
        game = self.game
        game.active = self.bot.id
        game.owners[11] = 0
        local = self.strategy.fallback_bot
        self.http.side_effect = [response(reserve=140), TimeoutError()]
        for number in (9, 10, 10, 11):
            game.round = number
            self.assertEqual(self.bot.choose_action(game), {"type": "roll"})
        self.http.assert_called_once()
        self.assertEqual(self.view()["current_reserve"], 75)
        self.assertEqual(self.view()["players"][0]["max_rent"], game.rent(11))
        self.assertEqual(local.base_reserve, 140)
        self.assertIn("140 $", game.events[0]["text"])
        game.round = 20
        with self.assertLogs("monopoly.llm", "ERROR"):
            self.bot.choose_action(game)
        self.assertEqual(self.strategy.local_reserve, 140)
        self.assertIs(self.strategy.fallback_bot, local)
        self.assertIn("Тайм-аут", game.events[0]["text"])
        self.assertEqual(self.http.call_count, 2)

    def test_review_and_other_phases_share_budget(self):
        os.environ["OPENROUTER_MAX_REQUESTS"] = "1"
        self.http.return_value = response(reserve=0)
        self.game.active = self.bot.id
        self.game.round = 10
        self.game.owners[1] = self.game.owners[3] = self.bot.id
        self.assertEqual(bot_step(self.game)["type"], "build")
        self.assertEqual(self.strategy.local_reserve, 0)
        self.assertIn("лимит", self.strategy.last_diagnostic["skipped"])
        self.auction()
        self.assertEqual(bot_step(self.game)["type"], "bid")
        self.http.assert_called_once()
        self.assertEqual(self.strategy.fallback_count, 0)

    def test_model_cannot_override_selected_lot_or_inject_actions(self):
        self.game.active = self.bot.id
        self.game.owners[1] = self.game.owners[3] = self.bot.id
        self.http.side_effect = [response(choice=1, lot=39), response(choice=True), response(choice=-1)]
        for number in (1, 2, 3):
            self.game.round = number
            with self.assertLogs("monopoly.llm", "ERROR"):
                action = bot_step(self.game)
            self.assertIn(action["lot"], (1, 3))
        self.assertEqual(self.strategy.fallback_count, 3)
