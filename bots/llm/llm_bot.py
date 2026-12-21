"""Движок создаёт отдельный LLMBot для каждого места в каждой партии."""

from bots.llm.agent import decide
from bots.smart_bot import SmartBot
from engine import BOARD, Game


def observe(game: Game) -> dict:
    """Публичные данные для решения о покупке."""
    pos = game.actor.pos
    return {
        "round": game.round,
        "phase": game.phase,
        "me": game.actor.id,
        "players": [{"id": p.id, "pos": p.pos, "cash": p.cash} for p in game.players],
        "lot": {"id": pos, "price": BOARD[pos].price},
        "choices": ["buy", "auction"],
        # TODO: добавить lot.group, board_size и owned_streets
    }


class LLMBot:
    def __init__(self, use_tools=False):
        self.use_tools = use_tools
        self.default_bot = SmartBot()
        # TODO: выберите бота на случай ошибки модели. Создайте его один раз на партию.
        # self.fallback_bot = ...
        self.fallback_count = 0

    def choose_action(self, game: Game) -> dict:
        # Плановые ходы SmartBot не считаются ошибками модели.
        if game.phase != "buy" or "buy" not in game.actions():
            return self.default_bot.choose_action(game)

        view = observe(game)
        action = decide(view, self.use_tools)
        if action in ({"type": "buy"}, {"type": "auction"}):
            return action

        self.fallback_count += 1
        # TODO: при ошибке модели передайте ход выбранному боту вместо SmartBot.
        # return self.fallback_bot.choose_action(game)
        return self.default_bot.choose_action(game)
