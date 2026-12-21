"""Стратегия покупки участков с заданным денежным резервом.

Что умеет:
- Держит денежный резерв (`reserve`) и не тратит его на покупки/торги/аукционы.
- Покупка: покупает участок при попадании, если цена <= (наличные - резерв), иначе выставляет на аукцион.
- Аукцион: поднимает ставку на +10, пока ставка <= номинала участка и <= бюджета.
- Долг: в фазе `debt` закладывает/продаёт имущество (mortgage, sell_building, sell_group), выбирая наименее убыточный вариант по соотношению рента/выручка.
- Заложенный участок после сделки (`transfer`): выкупает, если хватает денег с учётом резерва, иначе оставляет заложенным.
- Ответ на сделку (`reply`): принимает только выгодный/безопасный вариант по заложенному участку; в остальных случаях отклоняет.
- Перед броском: выкупает заложенные участки, если хватает бюджета, затем делает `roll`.
"""
from engine import BOARD


class SimpleBot:
    def __init__(self, reserve=0):
        if type(reserve) is not int or reserve < 0:
            raise ValueError("Резерв должен быть целым числом от нуля.")
        self.reserve = reserve

    def choose_action(self, game):
        player = game.actor
        budget = player.cash - self.reserve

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
