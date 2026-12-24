"""Одна партия на 100 раундов или локальный сайт. Без --live только показывает параметры."""

import argparse
import json
import os
import sys
from pathlib import Path
from tempfile import mkdtemp

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import engine
import tournament
from bots import math_bot
from bots.bots import BotConfig
from bots.llm import agent, compact, state

MODEL = "deepseek/deepseek-v4.1-flash-1214"
PROVIDER = "primalabs/mxfp4"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", choices=compact.STYLES, default="campaign")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--order",
        default="candidate,experienced,math",
        help="Порядок игроков через запятую. candidate означает LLM.",
    )
    parser.add_argument("--web", action="store_true", help="Запустить play.py с этим агентом")
    parser.add_argument("--port", type=int, default=18746, help="Локальный порт сайта")
    parser.add_argument("--live", action="store_true", help="Разрешить платные запросы OpenRouter")
    args = parser.parse_args()
    order = [name.strip() for name in args.order.split(",")]
    if sorted(order) != ["candidate", "experienced", "math"]:
        parser.error("Нужны три разных игрока candidate, experienced, math.")
    if not 0 <= args.seed < 2**32:
        parser.error("Укажи seed от 0 до 4294967295.")

    detail = f"сайт · порт {args.port}" if args.web else f"seed {args.seed} · {order}"
    print(f"{MODEL} · {PROVIDER} · {args.policy} · {detail}", flush=True)
    if not args.live:
        print("Запросов нет. Для запуска с платными запросами добавь --live.")
        return
    if not agent.settings()["OPENROUTER_API_KEY"]:
        parser.error("Укажи OPENROUTER_API_KEY в окружении или bots/llm/.env.")

    # Настройки меняются только в этом процессе, файлы конфигурации остаются прежними.
    root = Path("logs/llm/compact")
    root.mkdir(exist_ok=True, parents=True)
    folder = Path(mkdtemp(prefix=f"{args.policy}-{args.seed}-", dir=root))
    os.environ.update(
        OPENROUTER_MODEL=MODEL,
        OPENROUTER_PROVIDER=PROVIDER,
        OPENROUTER_URL="https://openrouter.ai/api/v1",
        OPENROUTER_TIMEOUT="32",
        OPENROUTER_MAX_TOKENS="320",
        OPENROUTER_REASONING="false",
        OPENROUTER_MAX_CALLS_PER_DECISION="3",
        OPENROUTER_USE_TOOLS="true",
        OPENROUTER_MAX_REQUESTS="1400",
        LLM_COMPACT_POLICY=args.policy,
        LLM_DECISION_RETRIES="2",
        LLM_EXPLAIN="true",
        LLM_LOG_DIR=str(folder),
    )
    if args.web:
        # Сервер и процессы турнира наследуют настройки только на время запуска.
        server = Path(__file__).resolve().parents[1] / "play.py"
        os.execv(sys.executable, [sys.executable, str(server), "--port", str(args.port)])
    engine.ROUND_LIMIT = math_bot.ROUND_LIMIT = state.ROUND_LIMIT = 100
    params = dict(
        compact_policy=args.policy,
        memory_mode="planner",
        use_tools=True,
        max_requests=1400,
        max_calls_per_decision=3,
    )
    bots = [
        BotConfig(name, "llm", params) if name == "candidate" else BotConfig(name, name, {})
        for name in order
    ]
    result = tournament.play_game(bots, seed=args.seed)
    tournament.save_tournament(folder, [result])
    print("Результаты и журнал решений", folder)
    for bot in result.bots:
        print(f"{bot.place}. {bot.name} · капитал {bot.capital} · {bot.outcome}")
    rows = [
        json.loads(line)
        for path in folder.glob("*/*decisions.jsonl")
        for line in path.read_text(encoding="utf-8").splitlines()
    ]
    paid = sum(row.get("cost") or 0 for row in rows)
    print(f"Стоимость по ответам с известной ценой ${paid:.5f}")


if __name__ == "__main__":
    main()
