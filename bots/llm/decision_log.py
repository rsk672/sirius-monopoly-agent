"""Журнал одного агента в одной партии. Каждое решение занимает одну строку JSONL."""

import json
from pathlib import Path
from tempfile import mkdtemp

from bots.llm.diagnostics import log


class DecisionLog:
    def __init__(self, directory):
        self.directory = None if directory.lower() == "off" else Path(directory)
        self.path = None
        self.number = 0

    def write(self, game, report, action):
        if self.directory is None:
            return

        self.number += 1
        source = "llm" if report["requests"] or action is None else "python"
        row = {
            "decision": self.number,
            "seed": game.seed,
            "round": game.round,
            "phase": game.phase,
            "player": game.actor.id,
            "cash": game.actor.cash,
            "source": source,
            "status": "failed" if action is None else "selected",
            "fallback": False,  # Совместимость с предыдущими выгрузками.
            "available_tools": report.get("available_tools", []),
            "tool_calls": [
                {"request": call.get("request"), "name": call["tool"],
                 "arguments": call["args"], "result": call["result"]}
                for call in report.get("tool_results", [])
            ],
            "action": action,
        }
        # Только проверенные поля. Не копируем настройки, сообщения модели и заголовки API.
        for key in ("requests", "requests_used", "attempt", "repair_reason", "short_retry", "error", "skipped",
                    "model", "provider", "style", "cost", "prompt_tokens", "completion_tokens", "ms",
                    "reasoning_tokens", "token_limit",
                    "model_action", "previous_offer_by_lot", "exceptions_lot_buyer_max",
                    "rejected_tool", "previous_limit",
                    "memory", "note", "planning", "feedback", "explanation", "context", "calls", "issues"):
            if key in report:
                row[key] = report[key]
        if game.phase == "reply":
            row["trade"] = game.trade
        elif game.phase == "auction":
            row["auction"] = {"lot": game.auction["lot"], "bid": game.auction["bid"]}
        elif game.phase == "buy":
            row["lot"] = game.actor.pos

        try:
            if self.path is None:
                # Отдельная папка даже при параллельных запусках с одним seed.
                self.directory.mkdir(parents=True, exist_ok=True)
                folder = mkdtemp(prefix=f"seed-{game.seed}-p{game.actor.id}-", dir=self.directory)
                self.path = Path(folder) / "decisions.jsonl"
                log.info("Журнал решений агента · %s", self.path)
            dest = self.path if action is not None else self.path.with_name("failed_decisions.jsonl")
            with dest.open("a", encoding="utf-8") as file:
                file.write(json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n")
        except (OSError, ValueError, TypeError) as err:
            self.directory = None
            log.warning("Запись решений отключена до конца партии · %s", type(err).__name__)
