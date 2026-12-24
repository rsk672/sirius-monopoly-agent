import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import httpx
from engine import Game, Player
from bots.bots import BotConfig


class AgentCase(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {
            "OPENROUTER_API_KEY": "unittest-dummy", "LLM_LOG_DIR": directory,
            "OPENROUTER_MAX_TOKENS": "2048",
        }, clear=True))
        self.enterContext(
            patch("bots.llm.agent.ENV_FILE", Path(self.enterContext(TemporaryDirectory())) / ".env")
        )
        self.http = self.enterContext(patch.object(httpx.HTTPTransport, "handle_request"))
        self.payloads = []
        self.remaining = []

        def reply(request):
            payload = json.loads(request.content)
            self.payloads.append(payload)
            body = json.loads(payload["messages"][1]["content"])
            msg = self.remaining.pop(0)
            if isinstance(msg, httpx.Response):
                return msg
            if callable(msg):
                msg = msg(body)
            return httpx.Response(
                200,
                json={
                    "choices": [{"finish_reason": "stop", "message": {"role": "assistant", **msg}}]
                },
            )

        self.http.side_effect = reply

    def game(self, **params):
        self.bot = BotConfig("LLM", "llm", params).create(0, 42)
        self.s = self.bot.strategy
        self.g = Game([self.bot, Player(1, "Opponent")])
        return self.g

    def choice(self, k, **params):
        self.remaining.append({"content": json.dumps(dict(action=k, **params))})

    def decisions(self):
        text = self.s.decision_log.path.read_text(encoding="utf-8")
        self.assertNotIn("unittest-dummy", text)
        self.assertNotIn("NOT_FOR_HISTORY", text)
        return [json.loads(line) for line in text.splitlines()]
