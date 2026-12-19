"""Зарегистрированные классы ботов доступны в форме новой партии."""
from engine import Log
from bots.simple_bot import SimpleBot


class GameEndLog(Log):
    pass


class BankruptLog(Log):
    pass


class GoToJailLog(Log):
    pass


class CardLog(Log):
    pass


class RepairLog(Log):
    pass


class StartBonusLog(Log):
    pass


class JailStayLog(Log):
    pass


class BailLog(Log):
    pass


class PassStartLog(Log):
    pass


class MoveLog(Log):
    pass


class RentRollLog(Log):
    pass


class RentPayLog(Log):
    pass


class TaxLog(Log):
    pass


class BuyLog(Log):
    pass


class AuctionNoBuyersLog(Log):
    pass


class ReleaseLog(Log):
    pass


class BuildLog(Log):
    pass


class SellListingLog(Log):
    pass


class OfferLog(Log):
    pass


class CounterOfferLog(Log):
    pass


class RejectOfferLog(Log):
    pass


class AuctionStartLog(Log):
    pass


class BidLog(Log):
    pass


class PassLog(Log):
    pass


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
    bot = game.actor
    action = bot.choose_action(game)
    if not game.apply(action):
        raise ValueError(f"{bot.name} выбрал недопустимое действие {action}.")
