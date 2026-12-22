"""Стратегия с резервом: покупает, торгуется за монополии, строит дома и принимает выгодные предложения.

Что умеет:
- Держит денежный резерв (`reserve`) и учитывает его при покупках, аукционах, стройке и сделках.
- Покупка: покупает участок при попадании, если цена <= бюджета, иначе выставляет на аукцион.
- Аукцион: поднимает ставку на +10, не выше номинала участка и бюджета.
- Долг: закрывает через банк (mortgage/sell_building/sell_group), выбирая наименее убыточный вариант.
- Залог после сделки (`transfer`): выкупает при наличии бюджета, иначе `keep_mortgage`.
- Стройка: перед броском строит дома/отель на доступном участке, если после стройки остаётся резерв (учитывает `BUILD_EXTRA_RESERVE`).
- Торговля: перед броском ищет чужой участок, который завершит свою монополию, и предлагает купить по номиналу (с учётом бюджета и `trade_limit`).
- Ответ на сделку: как продавец принимает цену >= номинала, иначе отклоняет; как покупатель на встречную цену соглашается только если цена <= номинала и <= бюджета.
- Перед броском: стройка -> выкуп залогов в бюджете -> попытка сделки для монополии -> `roll`.
"""
from engine import BOARD, GROUPS

BUILD_EXTRA_RESERVE = 0  # Дополнительный резерв наличных для стройки (сверх базового reserve).


class BuildBot:
    def __init__(self, reserve=0):
        if type(reserve) is not int or reserve < 0:
            raise ValueError("Резерв должен быть целым числом от нуля.")
        self.reserve = reserve

    def choose_action(self, game):
        player = game.actor
        budget = player.cash - self.reserve
        actions = game.actions()

        if game.phase == "debt":
            options = game.bank_options()
            for kind in ("mortgage", "sell_building", "sell_group"):
                if options[kind]:
                    lot = min(options[kind], key=lambda i: game.rent(i) / options[kind][i])
                    return {"type": kind, "lot": lot}

        if game.phase == "transfer":
            lot = game.trade["lot"]
            tile = BOARD[lot]
            if tile.mortgage + tile.interest <= budget:
                return {"type": "redeem", "lot": lot}
            return {"type": "keep_mortgage"}

        if game.phase == "buy":
            lot = BOARD[player.pos]
            if "buy" in actions and lot.price <= budget:
                return {"type": "buy"}
            return {"type": "auction"}

        if game.phase == "auction":
            lot = BOARD[game.auction["lot"]]
            next_bid = game.auction["bid"] + 10
            if next_bid <= lot.price and next_bid <= budget:
                return {"type": "bid"}
            return {"type": "pass"}

        if game.phase == "reply":
            return self._reply(game, player, budget)

        # Фаза броска: сначала стройка (если хватает с запасом), потом сделка.
        if "build" in actions:
            lot = self._find_build(game, player)
            if lot is not None:
                return {"type": "build", "lot": lot}
        for lot, cost in game.bank_options()["redeem"].items():
            if cost <= budget:
                return {"type": "redeem", "lot": lot}
        if "offer" in actions:
            offer = self._find_monopoly_offer(game, player, budget)
            if offer is not None:
                return offer
        if "roll" in actions:
            return {"type": "roll"}
        if "end_turn" in actions:
            return {"type": "end_turn"}
        return {"type": actions[0]}

    def _find_build(self, game, player):
        # Строим только там, где после стройки остаётся базовый reserve + BUILD_EXTRA_RESERVE.
        for index in game.developable(player):
            tile = BOARD[index]
            if player.cash - tile.build - self.reserve >= BUILD_EXTRA_RESERVE:
                return index
        return None

    def _reply(self, game, player, budget):
        deal = game.trade
        lot = BOARD[deal["lot"]]
        price = deal["price"]

        if not deal.get("countered"):
            # Мы — владелец, нам предлагают цену за наш участок.
            if price >= lot.price:
                return {"type": "accept"}
            return {"type": "reject"}

        # Мы — покупатель, получили встречную цену. Соглашаемся только если цена не выше номинала.
        if price <= budget and price <= lot.price:
            return {"type": "accept"}
        return {"type": "reject"}

    def _find_monopoly_offer(self, game, player, budget):
        # Ищем участок, который завершит нашу монополию (остальные в группе уже наши).
        for index in game.sale_lots(player):
            tile = BOARD[index]
            group = GROUPS.get(tile.group, ())
            if not group or not all(game.owners[j] == player.id for j in group if j != index):
                continue  # Монополия не сложится.
            if tile.price > min(budget, game.trade_limit(player, index)):
                continue  # Не хватает денег с учётом резерва.
            if game.trade_blocked(game.owners[index], index, tile.price):
                continue
            return {"type": "offer", "lot": index, "price": tile.price}
        return None
