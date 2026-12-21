"""Проверка одной покупки без сервера. С ключом отправляет один запрос модели."""
from bots.bots import BotConfig, bot_step
from bots.llm.llm_bot import DEFAULT_RESERVE
from engine import BOARD, Game, Player


def main():
    # Проверяем только покупку, не расходуя второй запрос на настройку резерва.
    bot = BotConfig("LLM", "llm", {"local_reserve": DEFAULT_RESERVE}).create(1, 42)
    game = Game([Player(0, "Игрок"), bot], seed=42, record=False)
    # Отдельная тестовая позиция, не затрагивающая партии в браузере.
    game.active = bot.id
    bot.pos = 11
    bot.cash = BOARD[bot.pos].price + 100  # Спорная покупка требует оценки модели.
    game.phase = "buy"
    bot_step(game)
    return 0 if bot.strategy.requests_used and not bot.strategy.fallback_count else 1


if __name__ == "__main__":
    raise SystemExit(main())
