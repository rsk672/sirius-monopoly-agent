import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from engine import Game, Player
from play import handle_api, sessions


class MovementTests(unittest.TestCase):
    @patch.dict("os.environ", LLM_LOG_DIR="off", OPENROUTER_MAX_REQUESTS="10")
    @patch("bots.llm.agent.decide", return_value={"type": "roll"})
    def test_human_card_and_bot_moves_logged_once(self, _model):
        state = handle_api("/api/new", {"bots": ["simple", "llm"], "seed": 42})
        ident = state["game_id"]
        self.addCleanup(sessions.pop, ident)
        request = {"game_id": ident, "version": 0, "action": {"type": "roll"}}
        with redirect_stdout(io.StringIO()) as output:
            after = handle_api("/api/action", request)
            self.assertEqual(after, handle_api("/api/action", request))
            for version in (1, 2, 3):
                state = handle_api("/api/advance", {"game_id": ident, "version": version})

        lines = output.getvalue().splitlines()
        self.assertEqual(len(lines), 4)
        self.assertIn("игрок 0 · Вы · 4 + 3 · 0 → 7", lines[0])
        self.assertIn("Карточка «Шанс» · 7 → 4", lines[1])
        self.assertIn("игрок 1 · Простой бот · 6 + 5 · 0 → 11", lines[2])
        self.assertIn("игрок 2 · ИИ-агент (LLM)", lines[3])
        self.assertEqual(after["last_move"], {"from": 0, "to": 4, "id": 0})
        moves = [e for e in reversed(state["events"]) if e["kind"] == "move"]
        self.assertEqual([e["id"] for e in moves], [0, 0, 1, 2])
        for event, line in zip(moves, lines):
            self.assertIn(event["text"], line)

    def test_jail_transfer_and_skipped_roll(self):
        game = Game([Player(0, "A", pos=23), Player(1, "B")], seed=42)
        game.apply({"type": "roll"})
        self.assertEqual(game.players[0].pos, 10)
        self.assertIn("23 → 30", game.events[1]["text"])
        self.assertIn("30 → 10", game.events[0]["text"])
        game.active = 0
        with patch.object(game, "random", side_effect=[0, 0.25]):
            game.apply({"type": "roll"})
        self.assertEqual(game.events[0]["kind"], "move")
        self.assertIn("пропуск хода в тюрьме", game.events[0]["text"])

    def test_pass_start_logged_before_round_transition(self):
        game = Game([Player(0, "A"), Player(1, "B", pos=33)], seed=42)
        game.active = 1
        game.apply({"type": "roll"})
        self.assertEqual(game.events[0]["round"], 1)
        self.assertEqual(game.round, 2)
        self.assertIn("33 → 0", game.events[0]["text"])
        self.assertEqual(game.players[1].cash, 1700)
