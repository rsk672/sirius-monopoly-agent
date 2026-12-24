"""Необязательный платный режим поиска. Ключ читается только при явном запуске."""

import json
import os

from .simulation import ROOT

MODEL = "anthropic/claude-sonnet-5.6"


class Router:
    def __init__(self, budget, blind=False):
        self.key = os.environ.get("OPENROUTER_API_KEY", "").strip()
        if not self.key:
            raise ValueError("Для live нужен OPENROUTER_API_KEY")
        self.spent = 0.0
        self.budget = budget
        self.prompt = (ROOT / "prompt.txt").read_text(encoding="utf-8")
        if blind:
            self.prompt = self.prompt.replace(
                "see what actually changed and adapt.",
                "the simulator will only disclose outcomes to the selector AFTER all six proposals. "
                "You see the original baseline and your earlier plans but not their scores. Explore diverse hypotheses.",
            ).replace(
                "You may stop early if the evidence is clear.",
                "Please propose all six distinct alternatives.",
            )

    def propose(self, view):
        import httpx

        payload = {
            "model": MODEL,
            "max_tokens": 1700,
            "provider": {
                "only": ["anthropic"],
                "allow_fallbacks": False,
                "max_price": {"prompt": 2, "completion": 10, "request": 0},
            },
            "messages": [
                {"role": "system", "content": self.prompt},
                {"role": "user", "content": json.dumps(view, ensure_ascii=False)},
            ],
        }
        # Грубая верхняя оценка до отправки. Лимит ключа задаётся у провайдера.
        size = len(json.dumps(payload, ensure_ascii=False).encode())
        reserve = ((size + 5000) * 2 + payload["max_tokens"] * 10) / 1e6 * 1.1
        if self.spent + reserve > self.budget:
            return {"tool": "stop", "reason": "Не хватает бюджета на следующий запрос"}
        response = httpx.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={"Authorization": "Bearer " + self.key},
            json=payload,
            timeout=45,
        )
        response.raise_for_status()
        data = response.json()
        cost = data.get("usage", {}).get("cost")
        if type(cost) not in (float, int) or not 0 <= cost <= reserve:
            raise RuntimeError("Невозможно подтвердить стоимость. Поиск остановлен.")
        self.spent += cost
        choice = data["choices"][0]
        text = choice["message"]["content"]
        if choice["finish_reason"] != "stop" or not text or self.key in text:
            raise ValueError("Некорректный ответ модели")
        return json.loads(
            text.strip().removeprefix("```json").removeprefix("```").removesuffix("```")
        )
