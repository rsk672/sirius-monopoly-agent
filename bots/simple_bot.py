"""Стратегия покупки участков с заданным денежным резервом."""
from engine import BOARD
from bots.base import Player


class SimpleBot(Player):
    def __init__(self, reserve=0):
        if type(reserve) is not int or reserve < 0:
            raise ValueError("Резерв должен быть целым числом от нуля.")
        self.reserve = reserve

    def choose_action(self, game):
        player = game.actor
        budget = player.cash - self.reserve

        if game.phase == "buy":
            lot = BOARD[player.pos]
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

