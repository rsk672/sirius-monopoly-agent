"""Зарегистрированные классы ботов доступны в форме новой партии."""
from bots.simple_bot import SimpleBot
BOTS = {}

def register_bot(code, name, bot_class):
    BOTS[code] = {"name": name, "bot_class": bot_class}


register_bot("simple", "Стратегический ИИ", SimpleBot)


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
