"""Стратегия покупки участков с заданным денежным резервом."""
from engine import BOARD, Game
from bots.base import Player

class SimpleBot(Player):
    def __init__(self, *args, reserve=0, **kwargs):
        super().__init__(*args, **kwargs)
        if type(reserve) is not int or reserve < 0:
            raise ValueError("Резерв должен быть целым числом от нуля.")
        self.reserve = reserve

    def choose_action(self, game: Game):
        budget = self.cash - self.reserve

        if game.phase == "buy":
            lot = BOARD[self.pos]
            if "buy" in game.actions() and lot.price <= budget:
                return {"type": "buy"}
            return {"type": "auction"}

        if game.phase == "auction":
            lot = BOARD[game.auction["lot"]]
            next_bid = game.auction["bid"] + 10
            if next_bid <= lot.price and next_bid <= budget:
                return {"type": "bid"}
            return {"type": "pass"}

        if game.phase == "reply":
            return {"type": "reject"}

        return {"type": "roll"}
