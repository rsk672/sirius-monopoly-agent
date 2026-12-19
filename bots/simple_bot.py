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

        if game.phase == "debt":
            options = game.bank_options()
            for kind in ("mortgage", "sell_building", "sell_group"):
                if options[kind]:
                    lot = min(options[kind], key=lambda i: game.rent(i) / options[kind][i])
                    return {"type": kind, "lot": lot}

        if game.phase == "transfer":
            lot = game.trade["lot"]
            if BOARD[lot].mortgage + BOARD[lot].interest <= budget:
                return {"type": "redeem", "lot": lot}
            return {"type": "keep_mortgage"}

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
            deal = game.trade
            lot = deal["lot"]
            if game.mortgaged[lot]:
                tile = BOARD[lot]
                value = tile.price - tile.mortgage
                if deal["from"] == player.id:
                    if deal["price"] + tile.interest <= min(value, budget):
                        return {"type": "accept"}
                elif deal["price"] >= value:
                    return {"type": "accept"}
            return {"type": "reject"}

        for lot, cost in game.bank_options()["redeem"].items():
            if cost <= budget:
                return {"type": "redeem", "lot": lot}
        return {"type": "roll"}
