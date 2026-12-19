"""Зарегистрированные классы ботов доступны в форме новой партии."""
from simple_bot import SimpleBot
from trading_bot import TradingBot
from build_bot import BuildBot
from smart_bot import SmartBot
from random_bot import RandomBot

BOTS = {}


def register_bot(code, name, bot_class):
    BOTS[code] = {"name": name, "bot_class": bot_class}


register_bot("simple", "Простой бот", SimpleBot)
register_bot("trading", "Торгующий бот", TradingBot)
register_bot("build", "Строящий бот", BuildBot)
register_bot("smart", "Умный бот", SmartBot)
register_bot("random", "Случайный бот", RandomBot)

def make_bot(player):
    """Настройки принадлежат конкретному игроку в конкретной партии."""
    bot_class = BOTS[player.style]["bot_class"]
    return bot_class(**player.bot_params)


def bot_step(game):
    """Одно решение. Бот предлагает действие, движок его проверяет."""
    player = game.actor
    if player.kind != "bot" or game.phase == "end":
        raise ValueError("Сейчас бот не может ходить.")
    bot = make_bot(player)
    action = bot.choose_action(game)
    if not game.apply(action):
        raise ValueError(f"{player.name} выбрал недопустимое действие {action}.")
