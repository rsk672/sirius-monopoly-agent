from pathlib import Path
from random import Random
import tempfile
import unittest

from bots.bots import BotConfig, bot_step
from engine import Game, Player, UINT32, random_streams
from ml.snapshot import (
    GameSnapshot,
    capture_game,
    copy_game,
    load_snapshot,
    reseed_game,
    restore_game,
    save_snapshot,
    snapshot_from_bytes,
    snapshot_to_bytes,
    state_fingerprint,
)


def make_bot_game(seed=2024):
    players = [
        BotConfig("A", "simple", {}).create(0, seed),
        BotConfig("B", "simple", {}).create(1, seed),
    ]
    return Game(players, seed=seed, record=False)


def advance(game, steps):
    for _ in range(steps):
        if game.phase == "end":
            break
        bot_step(game)
    return game


def filled_game():
    """Партия с нетривиальным состоянием всех основных полей."""
    game = Game([Player(0, "A"), Player(1, "B"), Player(2, "C")], seed=777)
    game.owners[1] = 0
    game.owners[3] = 0
    game.levels[1] = 3
    game.levels[3] = 2
    game.owners[5] = 1
    game.mortgaged[5] = True
    game.players[0].cash = 321
    game.players[0].pos = 17
    game.players[0].tokens = ["Шанс"]
    game.players[0].last_roll = [2, 5]
    game.players[1].jail = 2
    game.players[2].out = True
    game.bankruptcies[2] = "налог"
    game.active = 1
    game.round = 4
    game.phase = "debt"
    game.built = True
    game.trade_count = 2
    game.doubles = 1
    game.dice = [3, 3]
    game.debts = [dict(payer=1, amount=120, reason="аренда", recipient=0, move_after=False)]
    game.trade = dict(**{"from": 1, "to": 0, "lot": 5, "price": 90, "countered": True})
    game.auction = dict(lot=6, bid=40, leader=1, next=2, dropped=[False, False, True])
    game.sent_trades[(0, 1)] = 80
    game.last_move = dict(**{"from": 15, "to": 17, "id": 0})
    game.last_card = {"kind": "Шанс", "title": "Назад на 3 клетки", "back": True}
    return game


class SnapshotTests(unittest.TestCase):
    def test_capture_does_not_mutate_original_and_copies_full_state(self):
        game = filled_game()
        fingerprint = state_fingerprint(game)
        snapshot = capture_game(game, meta={"position_id": "p1"})

        self.assertEqual(snapshot.meta, {"position_id": "p1"})
        self.assertIsNot(snapshot.game, game)
        self.assertEqual(state_fingerprint(snapshot.game), fingerprint)
        self.assertEqual(state_fingerprint(snapshot.game, include_rng=True),
                         state_fingerprint(game, include_rng=True))

        # Мутация копии не затрагивает оригинал и метаданные игроков.
        clone = snapshot.game
        clone.owners[1] = 2
        clone.levels[1] = 5
        clone.mortgaged[5] = False
        clone.players[0].cash = 9999
        clone.players[0].tokens.append("Казна")
        clone.debts[0]["amount"] = 1
        clone.trade["price"] = 1
        clone.auction["bid"] = 100
        clone.sent_trades[(0, 1)] = 1

        self.assertEqual(state_fingerprint(game), fingerprint)
        self.assertNotEqual(state_fingerprint(clone), fingerprint)
        self.assertNotEqual(state_fingerprint(clone, include_rng=True),
                            state_fingerprint(game, include_rng=True))

    def test_mutating_original_does_not_change_snapshot(self):
        game = filled_game()
        snapshot = capture_game(game)
        before = state_fingerprint(snapshot.game)
        game.players[0].cash = 0
        game.owners[1] = -1
        game.debts.clear()
        self.assertEqual(state_fingerprint(snapshot.game), before)

    def test_capture_drops_logger(self):
        game = filled_game()
        seen = []
        game.logger = seen.append
        snapshot = capture_game(game)
        self.assertIsNone(snapshot.game.logger)
        self.assertIs(game.logger.__self__, seen)
        self.assertEqual(state_fingerprint(snapshot.game), state_fingerprint(game))

    def test_copy_game_preserves_rng_and_state(self):
        game = make_bot_game()
        advance(game, 30)
        before = state_fingerprint(game, include_rng=True)
        clone = copy_game(game)
        self.assertEqual(state_fingerprint(clone, include_rng=True), before)
        self.assertEqual(clone.rng, game.rng)
        for original, copied in zip(game.players, clone.players):
            self.assertEqual(copied.rng.getstate(), original.rng.getstate())

        original_reserve = game.players[0].strategy.reserve
        clone.players[0].strategy.reserve = 1234
        self.assertEqual(game.players[0].strategy.reserve, original_reserve)
        advance(clone, 30)
        self.assertEqual(state_fingerprint(game, include_rng=True), before)

    def test_restore_same_seed_reproducible(self):
        game = make_bot_game(seed=31415)
        advance(game, 35)
        snapshot = capture_game(game)
        base = state_fingerprint(snapshot.game, include_rng=True)

        seed = 9_000_001
        first = restore_game(snapshot, seed)
        second = restore_game(snapshot, seed)

        self.assertEqual(state_fingerprint(first, include_rng=True),
                         state_fingerprint(second, include_rng=True))
        self.assertEqual(first.seed, seed)
        self.assertEqual(first.rng, random_streams(seed))
        for player in first.players:
            expected = Random(f"{seed}:bot:{player.name}")
            self.assertEqual(player.rng.getstate(), expected.getstate())

        advance(first, 120)
        advance(second, 120)
        self.assertEqual(state_fingerprint(first, include_rng=True),
                         state_fingerprint(second, include_rng=True))
        # Исходный снимок и его RNG не изменились.
        self.assertEqual(state_fingerprint(snapshot.game, include_rng=True), base)

    def test_different_seeds_diverge(self):
        game = make_bot_game(seed=2718)
        advance(game, 35)
        snapshot = capture_game(game)
        seed = 12_345_678
        first = restore_game(snapshot, seed)
        advance(first, 150)
        first_fp = state_fingerprint(first)

        divergent = False
        for offset in range(1, 10):
            other = restore_game(snapshot, seed + offset)
            advance(other, 150)
            if state_fingerprint(other) != first_fp:
                divergent = True
                break
        self.assertTrue(divergent)

    def test_reseed_game_changes_only_future_randomness(self):
        game = filled_game()
        before_without_rng = state_fingerprint(game)
        reseed_game(game, 55)
        self.assertEqual(state_fingerprint(game), before_without_rng)
        self.assertEqual(game.seed, 55)
        self.assertEqual(game.rng, random_streams(55))

    def test_restore_rejects_bad_seed(self):
        snapshot = capture_game(filled_game())
        for bad in (-1, UINT32 + 1, 1.5, "42", None):
            with self.assertRaises(ValueError):
                restore_game(snapshot, bad)

    def test_serialization_roundtrip_and_file_io(self):
        game = make_bot_game(seed=555)
        advance(game, 25)
        snapshot = capture_game(game)
        data = snapshot_to_bytes(snapshot)
        restored = snapshot_from_bytes(data, continuation_seed=777)
        self.assertEqual(restored.seed, 777)
        self.assertIsNone(restored.logger)
        self.assertEqual(state_fingerprint(restored), state_fingerprint(snapshot.game))

        # Без seed восстанавливается сохранённый RNG.
        preserved = snapshot_from_bytes(data)
        self.assertEqual(state_fingerprint(preserved, include_rng=True),
                         state_fingerprint(snapshot.game, include_rng=True))

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pos.pkl"
            size = save_snapshot(snapshot, path)
            self.assertEqual(size, len(data))
            loaded = load_snapshot(path, continuation_seed=778)
            self.assertEqual(state_fingerprint(loaded), state_fingerprint(snapshot.game))
            self.assertEqual(loaded.seed, 778)

    def test_fingerprint_sensitive_to_each_major_group_of_fields(self):
        game = filled_game()
        original = state_fingerprint(game)
        mutations = [
            lambda g: g.players[0].__setattr__("pos", 5),
            lambda g: g.players[0].__setattr__("jail", 1),
            lambda g: g.players[0].tokens.append("Казна"),
            lambda g: g.__setattr__("active", 0),
            lambda g: g.__setattr__("round", 9),
            lambda g: g.__setattr__("phase", "roll"),
            lambda g: g.__setattr__("doubles", 2),
            lambda g: g.mortgaged.__setitem__(5, False),
            lambda g: g.debts.clear(),
        ]
        for mutate in mutations:
            clone = capture_game(game).game
            mutate(clone)
            self.assertNotEqual(state_fingerprint(clone), original)


if __name__ == "__main__":
    unittest.main()
