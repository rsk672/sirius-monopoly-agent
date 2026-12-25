"""Список стратегий и общий способ создать бота для сайта и турнира."""
from dataclasses import dataclass

from bots.base import Bot
from bots.arena.bot import ArenaBot
from bots.simple_bot import SimpleBot
from bots.trading_bot import TradingBot
from bots.build_bot import BuildBot
from bots.smart_bot import SmartBot
from bots.random_bot import RandomBot
from bots.experienced_bot import ExperiencedBot
from bots.hunter_bot import HunterBot
from bots.math_bot import MathBot
from bots.llm.llm_bot import LLMBot

BOTS = {}


def register_bot(code, name, bot_class):
    BOTS[code] = {"name": name, "bot_class": bot_class}


register_bot("simple", "Простой бот", SimpleBot)
register_bot("trading", "Торгующий бот", TradingBot)
register_bot("build", "Строящий бот", BuildBot)
register_bot("smart", "Умный бот", SmartBot)
register_bot("random", "Случайный бот", RandomBot)
register_bot("experienced", "Опытный бот", ExperiencedBot)
register_bot("math", "Математический бот", MathBot)
register_bot("hunter", "Охотник", HunterBot)
register_bot("arena", "Обученный бот", ArenaBot)
register_bot("llm", "ИИ-агент (LLM)", LLMBot)


@dataclass
class BotConfig:
    name: str
    code: str
    params: dict

    def create(self, seat, seed):
        if self.code not in BOTS:
            raise ValueError(f"Неизвестный бот {self.code!r}.")
        if not isinstance(self.params, dict):
            raise ValueError("Проверьте параметры бота.")
        params = self.params.copy()
        if self.code == "llm":
            # Резерв от общей формы и прежние флаги из старых TOML не нужны агенту.
            for key in ("reserve", "llm_debt", "llm_redeem"):
                params.pop(key, None)
        strategy = BOTS[self.code]["bot_class"](**params)
        return Bot(seat, self.name, seed, strategy)


def prepare_bots(game):
    """Инициализация ИИ-агента без запроса к модели до первого броска."""
    for player in game.players:
        if isinstance(player, Bot) and isinstance(player.strategy, LLMBot):
            player.strategy.start_game(game, player)


def bot_step(game):
    """Одно успешное действие. После него game.actor может измениться."""
    bot = game.actor
    if game.phase == "end" or bot.kind != "bot":
        raise ValueError("Сейчас бот не может ходить.")
    action = bot.choose_action(game)
    if not game.apply(action):
        raise ValueError(f"Seed {game.seed}, раунд {game.round}, {game.phase}: "
                         f"{bot.name} выбрал недопустимое действие {action}.")
    return action
