"""Общий для стратегий игрок. Создаётся один раз на партию."""
from random import Random

from engine import Game, Player


class Bot(Player):
    def __init__(self, id: int, name: str, seed: int, strategy):
        super().__init__(id=id, name=name, kind="bot")
        self.strategy = strategy
        # Пересадка игрока за столом не меняет его поток случайных чисел.
        self.rng = Random(f"{seed}:bot:{name}")

    def choose_action(self, game: Game) -> dict:
        return self.strategy.choose_action(game)
