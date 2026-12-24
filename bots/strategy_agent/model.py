"""Запросы переговорщика к OpenRouter. Ключ остаётся на сервере."""

import json
import os

from bots.llm import agent

MODEL = "google/gemma-4-26b-a4b-it"
MODELS = {
    "gemma": ("Gemma", MODEL),
    "oss": ("GPT-OSS-120B", "openai/gpt-oss-120b"),
    "mistral": ("Mistral 5 Nano", "mistralai/mistral-5-nano"),
    "flash": ("Mistral 5 Flash", "mistralai/mistral-5-flash"),
}


def key():
    return os.getenv("STRATEGY_LIVE_KEY") or agent.settings()["OPENROUTER_API_KEY"]


class ModelClient:
    """Счётчики и лимит принадлежат одному игроку в одной партии."""

    def __init__(self, model):
        if not isinstance(model, str) or model not in MODELS:
            raise ValueError("Выберите модель переговорщика из списка.")
        self.model_label, self.model = MODELS[model]
        self.calls = 0
        self.spent = 0.0
        self.cost_limit = 0.008 if model == "gemma" else 0.018

    def request_payload(self, messages):
        payload = {
            "messages": messages, "model": self.model, "max_tokens": 360, "temperature": 0,
            "reasoning": {"enabled": False}, "response_format": {"type": "json_object"},
            "provider": {
                "order": ["deepinfra", "inworld", "nextbit"],
                "only": ["deepinfra", "inworld", "nextbit", "chutes", "darkbloom"],
                "max_price": {"prompt": 0.08, "completion": 0.35, "request": 0},
            },
        }
        if self.model != MODEL:
            payload["provider"] = {"max_price": {"prompt": 0.16, "completion": 0.60, "request": 0}}
            payload["reasoning"] = {"effort": "low", "exclude": True}
            payload["max_tokens"] = 900 if self.model == MODELS["oss"][1] else 2400
            if self.model == MODELS["flash"][1]:
                payload["provider"]["max_price"].update(prompt=0.215, completion=0.61)
            if self.model == MODELS["mistral"][1]:
                payload["max_tokens"] = 6000
                payload["provider"]["max_price"].update(prompt=0.11, completion=0.31)
        return payload

    @staticmethod
    def allowance(payload):
        price = payload["provider"]["max_price"]
        size = len(json.dumps(payload, ensure_ascii=False).encode())
        return ((size + 2500) * price["prompt"] + payload["max_tokens"] * price["completion"]) / 1e6 * 1.1

    def ask(self, messages):
        import httpx

        payload = self.request_payload(messages)
        allowance = self.allowance(payload)
        if self.spent + allowance > self.cost_limit:
            raise RuntimeError("budget")
        token = key()
        if not token:
            raise RuntimeError("offline")
        self.calls += 1
        try:
            response = httpx.post(
                "https://openrouter.ai/api/v1/chat/completions",
                headers={"Authorization": "Bearer " + token},
                json=payload,
                timeout=12,
            )
            response.raise_for_status()
        except (httpx.HTTPError, OSError) as exc:
            raise RuntimeError("network") from exc
        data = response.json()
        price = data.get("usage", {}).get("cost")
        if type(price) not in (float, int) or not 0 <= price <= allowance:
            raise RuntimeError("meter")
        self.spent += price
        choice = data["choices"][0]
        text = choice["message"].get("content")
        if choice["finish_reason"] != "stop" or not isinstance(text, str) or token in text:
            raise ValueError("incomplete")
        text = text.strip()
        if text.startswith("```") and text.endswith("```"):
            text = text[3:-3].strip()
            if text[:4].lower() == "json":
                text = text[4:].strip()
        reply = json.loads(text)
        if (
            not isinstance(reply, dict)
            or not isinstance(reply.get("reason"), str)
            or not reply["reason"].strip()
        ):
            raise ValueError("answer")
        return reply
