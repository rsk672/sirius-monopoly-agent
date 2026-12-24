import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from bots.bots import BotConfig, bot_step
from bots.simple_bot import SimpleBot
from engine import Game, Player
from play import handle_api, sessions
from tournament import (load_games, main as tournament_main, play_game, play_tournament,
                        resolve_paths, results, run_tournament, save_tournament, standings)


class TournamentTests(unittest.TestCase):
    def test_bad_action_is_an_error(self):
        bot = BotConfig("A", "simple", {}).create(0, 42)
        game = Game([bot, Player(1, "B")])
        with patch.object(bot, "choose_action", return_value={"type": "pass"}):
            with self.assertRaisesRegex(ValueError, "недопустимое"):
                bot_step(game)
        self.assertEqual(game.phase, "roll")

    def test_capital_and_tied_places(self):
        players = [Player(0, "A", cash=100), Player(1, "B", cash=40), Player(2, "C", cash=100)]
        game = Game(players)
        game.owners[1] = 1  # участок за 60
        game._finish("capital")
        stats = results(game, 0, [0, 0, 0])
        self.assertEqual([p.outcome for p in stats.bots], ["draw"] * 3)
        players[1].cash = 50
        game._finish("capital")
        stats = results(game, 0, [2, 4, 1])
        self.assertEqual([p.place for p in stats.bots], [2, 1, 2])
        self.assertEqual(stats.bots[1].outcome, "winner")
        self.assertEqual(stats.bots[1].action_count, 4)

    def test_elimination_order_and_zero_cash(self):
        game = Game([Player(i, str(i), cash=0) for i in range(3)])
        for seat in (2, 0):
            game._transfer(game.players[seat], 1, None, "налог")
        game._advance()
        stats = results(game, 0, [0, 0, 0])
        self.assertEqual(stats.end_type, "survival")
        self.assertEqual([p.place for p in stats.bots], [2, 1, 3])
        self.assertEqual(stats.bots[1].outcome, "winner")
        self.assertEqual(stats.bots[2].bankruptcy_reason, "налог")

    def test_auction_decisions_belong_to_bidder(self):
        decisions = [0, 0]
        bidders = []
        choose = SimpleBot.choose_action

        def count(bot, game):
            seat = game.actor.id
            decisions[seat] += 1
            if game.phase == "auction" and seat != game.active:
                bidders.append(seat)
            return choose(bot, game)

        configs = [BotConfig("A", "simple", {"reserve": 2000}), BotConfig("B", "simple", {})]
        with patch.object(SimpleBot, "choose_action", count):
            stats = play_game(configs, 42)
        self.assertTrue(bidders)
        self.assertEqual([b.action_count for b in stats.bots], decisions)

    def test_jail_turns_counted_at_turn_start(self):
        from analytics import GameAnalytics

        game = Game([Player(0, "A"), Player(1, "B")])
        game.players[0].jail = 3
        analytics = GameAnalytics(2)
        analytics.start(game)
        snapshot = {"phase": "roll", "actor": 0, "trade": None, "auction": None}
        game.active = 1
        analytics.after_action(game, snapshot, {"type": "roll"})
        game.players[1].jail = 2
        game.active = 0
        analytics.after_action(game, {**snapshot, "actor": 1}, {"type": "roll"})
        self.assertEqual([p.turns_played for p in analytics.players], [2, 1])
        self.assertEqual([p.jail_turns for p in analytics.players], [2, 0])

    @patch("engine.TRADE_LIMIT", 3)
    def test_trade_limit_counts_proposals_until_next_player(self):
        game = Game([Player(0, "A"), Player(1, "B")])
        game.owners[1] = 1
        game.owners[3] = 0
        for price in (50, 70, 90):
            self.assertTrue(game.apply({"type": "offer", "lot": 1, "price": price}))
            self.assertTrue(game.apply({"type": "counter", "price": price + 10}))
            self.assertTrue(game.apply({"type": "reject"}))
        self.assertEqual(game.trade_count, 3)
        self.assertFalse(game.apply({"type": "offer", "lot": 1, "price": 110}))
        self.assertNotIn("sell", game.actions())
        game.doubles = 1
        game._advance()
        self.assertEqual(game.trade_count, 3)
        game.doubles = 0
        game._advance()
        self.assertEqual(game.trade_count, 0)
        self.assertIn("sell", game.actions())

    def test_offer_for_same_lot_must_increase_during_turn(self):
        game = Game([Player(0, "A"), Player(1, "B")])
        game.owners[1] = 1  # участок B
        offer = {"type": "offer", "lot": 1, "price": 100}
        reject = {"type": "reject"}
        self.assertTrue(game.apply(offer))
        self.assertTrue(game.apply(reject))
        self.assertFalse(game.apply(offer))
        self.assertFalse(game.apply({"type": "offer", "lot": 1, "price": 99}))
        self.assertTrue(game.apply({"type": "offer", "lot": 1, "price": 101}))
        self.assertTrue(game.apply(reject))
        game.doubles = 0
        game._advance()
        game._advance()
        self.assertTrue(game.apply({"type": "offer", "lot": 1, "price": 99}))

    def test_sell_for_same_lot_is_tracked_per_buyer(self):
        game = Game([Player(0, "A"), Player(1, "B"), Player(2, "C")])
        game.owners[1] = 1  # участок B
        game.active = 1
        sell = {"type": "sell", "lot": 1, "buyer": 0, "price": 100}
        self.assertTrue(game.apply(sell))
        self.assertTrue(game.apply({"type": "reject"}))
        # Другому покупателю ту же цену предложить можно.
        self.assertTrue(game.apply({"type": "sell", "lot": 1, "buyer": 2, "price": 100}))
        self.assertTrue(game.apply({"type": "reject"}))
        self.assertFalse(game.apply({"type": "sell", "lot": 1, "buyer": 2, "price": 100}))
        self.assertFalse(game.apply({"type": "sell", "lot": 1, "buyer": 2, "price": 101}))
        self.assertTrue(game.apply({"type": "sell", "lot": 1, "buyer": 2, "price": 99}))

    def test_reproducible_tournament(self):
        config = {"round_count": 4, "seed_start": 42, "bots": [
            {"class": "simple", "name": "A"},
            {"class": "simple", "name": "B", "config": {"reserve": 200}},
        ]}
        games = list(run_tournament(config))
        self.assertEqual(games, list(run_tournament(config)))
        self.assertEqual([g.seed for g in games], [42, 43, 44, 45])
        self.assertEqual([g.bots[0].name for g in games], ["B", "B", "A", "B"])
        self.assertEqual(standings(games), handle_api("/api/tournament", config))

    def test_random_seats_and_new_seed_every_game(self):
        config = {"round_count": 6, "seed_start": 10, "bots": [
            {"class": "simple", "name": "A"},
            {"class": "simple", "name": "B"},
            {"class": "simple", "name": "C"},
            {"class": "simple", "name": "D"},
        ]}
        games = list(run_tournament(config))
        self.assertEqual([g.seed for g in games], [10, 11, 12, 13, 14, 15])
        orders = [tuple(bot.name for bot in game.bots) for game in games]
        self.assertTrue(all(set(order) == {"A", "B", "C", "D"} for order in orders))
        self.assertGreater(len(set(orders)), 1)

    def test_parallel_tournament_matches_sequential(self):
        config = {"round_count": 6, "seed_start": 42, "bots": [
            {"class": "simple", "name": "A"},
            {"class": "simple", "name": "B", "config": {"reserve": 200}},
        ]}
        expected = list(run_tournament(config))
        self.assertEqual(list(run_tournament({**config, "workers": 3})), expected)
        self.assertEqual(handle_api("/api/tournament", {**config, "workers": 2}),
                         standings(expected))

    def test_bad_worker_count(self):
        config = {"round_count": 2, "seed_start": 0, "workers": 0, "bots": [
            {"class": "simple", "name": "A"},
            {"class": "simple", "name": "B"},
        ]}
        with self.assertRaisesRegex(ValueError, "процессов"):
            list(run_tournament(config))

    def test_tournament_folder_and_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "a"
            folder.mkdir()
            (folder / "tournament.toml").write_text(
                'round_count = 4\nseed_start = 42\n'
                '[[bots]]\nname = "A"\nclass = "simple"\n'
                '[[bots]]\nname = "B"\nclass = "simple"\n'
                'config = { reserve = 200 }\n', encoding="utf-8")
            config_path, out_dir = resolve_paths(str(folder))
            self.assertEqual((config_path, out_dir), (folder / "tournament.toml", folder))
            self.assertEqual(resolve_paths(str(folder / "tournament.toml")), (folder / "tournament.toml", folder))

            config = {"round_count": 2, "seed_start": 42, "bots": [
                {"class": "simple", "name": "A"},
                {"class": "simple", "name": "B", "config": {"reserve": 200}},
            ]}
            partial = play_tournament(config, folder)
            self.assertTrue((folder / "players.csv").exists())
            self.assertTrue((folder / "games.csv").exists())
            self.assertTrue((folder / "standings.csv").exists())
            self.assertEqual(load_games(folder), partial)

            full_config = {**config, "round_count": 4}
            expected = list(run_tournament(full_config))
            resumed = play_tournament(full_config, folder, resume=True, target=str(folder))
            self.assertEqual(resumed, expected)
            self.assertEqual(load_games(folder), expected)
            self.assertEqual([g.game_id for g in resumed], [0, 1, 2, 3])
            self.assertEqual(len((folder / "games.csv").read_text(encoding="utf-8").splitlines()), 5)

    @unittest.skipUnless(importlib.util.find_spec("matplotlib"), "matplotlib не установлен")
    def test_tournament_launch_builds_charts(self):
        from charts import CHARTS

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "charts"
            folder.mkdir()
            (folder / "tournament.toml").write_text(
                '[config]\nround_count = 2\nseed_start = 42\nworkers = 1\n'
                'bots = [\n'
                '  { name = "A", class = "simple", config = {} },\n'
                '  { name = "B", class = "simple", config = { reserve = 200 } },\n'
                ']\n',
                encoding="utf-8")
            with patch.object(sys, "argv", ["tournament.py", str(folder)]), \
                    contextlib.redirect_stdout(io.StringIO()):
                tournament_main()
            for name in CHARTS:
                chart = folder / name
                self.assertTrue(chart.exists(), name)
                self.assertGreater(chart.stat().st_size, 1000)

    def test_resume_parallel_matches_sequential(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            config = {"round_count": 6, "seed_start": 7, "workers": 3, "bots": [
                {"class": "simple", "name": "A"},
                {"class": "simple", "name": "B", "config": {"reserve": 200}},
            ]}
            expected = list(run_tournament(config))
            first = play_tournament({**config, "round_count": 2, "workers": 1}, folder)
            self.assertEqual(len(first), 2)
            self.assertEqual(play_tournament(config, folder, resume=True), expected)
            self.assertEqual(load_games(folder), expected)


class WebTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(sessions.clear)
        self.initial = handle_api("/api/new", {"bot": "simple", "seed": 42})
        self.game_id = self.initial["game_id"]

    def test_web_game_keeps_bot_and_ignores_duplicate_action(self):
        bot = sessions[self.game_id].game.players[1]
        strategy = bot.strategy
        request = {"game_id": self.game_id, "version": 0, "action": {"type": "roll"}}
        after = handle_api("/api/action", request)
        self.assertEqual(after, handle_api("/api/action", request))
        self.assertEqual(after["version"], 1)
        self.assertEqual(after["players"][0]["cash"], 1300)
        self.assertEqual(self.initial["events"], [])
        for v in (1, 2):
            after = handle_api("/api/advance", {"game_id": self.game_id, "version": v})
        self.assertIs(bot, sessions[self.game_id].game.players[1])
        self.assertIs(bot.strategy, strategy)
        self.assertEqual(after["owners"][11], 1)
        self.assertEqual(after["events"][0]["kind"], "buy")
        self.assertNotIn("rng", json.dumps(after))

    def test_strategy_per_seat_and_private_memory(self):
        class CountingStrategy:
            def __init__(self, reserve):
                self.calls = 0

            def choose_action(self, game):
                self.calls += 1
                return {"type": "roll"}

        from bots.bots import BOTS
        entry = {"name": "Счётчик", "bot_class": CountingStrategy}
        with patch.dict(BOTS, {"count": entry}):
            state = handle_api("/api/new", {"bots": ["count", "simple", "count"],
                               "seed": 42, "bot_params": {"reserve": 100}})
        game = sessions[state["game_id"]].game
        a, b, c = game.players[1:]
        self.assertEqual(b.strategy.reserve, 100)
        self.assertNotEqual(a.name, c.name)
        game.active = a.id
        a.choose_action(game)
        self.assertEqual((a.strategy.calls, c.strategy.calls), (1, 0))
        dice = game.rng.copy()
        self.assertEqual(game.random("bot"), BotConfig(a.name, "simple", {}).create(3, 42).rng.random())
        self.assertEqual(game.rng, dice)

    def test_wrong_actor_and_unknown_session(self):
        with self.assertRaises(ValueError):
            handle_api("/api/advance", {"game_id": self.game_id, "version": 0})
        with self.assertRaises(ValueError):
            handle_api("/api/action", {"game_id": "missing", "version": 0})
