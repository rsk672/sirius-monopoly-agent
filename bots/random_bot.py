"""Случайный бот: выбирает случайное допустимое действие.

Что умеет:
- Параметр `reserve` принимает для совместимости, но не использует в логике.
- Все случайные решения детерминированы через `game.random("bot")` (зависят от seed партии).
- Долг: случайно выбирает доступное банковское действие и участок.
- Залог после сделки (`transfer`): с вероятностью 50% выкупает (если доступно), иначе `keep_mortgage`.
- Покупка: с вероятностью 50% покупает, иначе отправляет на аукцион.
- Аукцион: при достаточных деньгах с вероятностью 50% повышает ставку (`bid`), иначе пасует.
- Ответ на сделку: может случайно сделать `counter` в допустимом диапазоне; иначе случайно принимает/отклоняет.
- Обычный ход: собирает допустимые действия (roll/bail/release/end_turn, банковские действия, стройка, offer/sell) и выбирает случайное.
- Сделки: формирует `offer`/`sell` со случайной ценой в пределах `trade_limit`.
"""


class RandomBot:
    def __init__(self, reserve=0):
        # reserve принимаем для совместимости с формой запуска.
        self.reserve = reserve

    def _pick(self, game, items):
        return items[int(game.random("bot") * len(items))]

    def choose_action(self, game):
        player = game.actor
        actions = game.actions()

        if game.phase == "debt":
            options = game.bank_options()
            kinds = [k for k in ("mortgage", "sell_building", "sell_group", "redeem") if options.get(k)]
            kind = self._pick(game, kinds)
            lot = self._pick(game, list(options[kind].keys()))
            return {"type": kind, "lot": lot}

        if game.phase == "transfer":
            options = game.bank_options().get("redeem", {})
            if "redeem" in actions and options and game.random("bot") < 0.5:
                lot = self._pick(game, list(options.keys()))
                return {"type": "redeem", "lot": lot}
            return {"type": "keep_mortgage"}

        if game.phase == "buy":
            if "buy" in actions and game.random("bot") < 0.5:
                return {"type": "buy"}
            return {"type": "auction"}

        if game.phase == "auction":
            next_bid = game.auction["bid"] + 10
            if "bid" in actions and player.cash >= next_bid and game.random("bot") < 0.5:
                return {"type": "bid"}
            return {"type": "pass"}

        if game.phase == "reply":
            deal = game.trade
            buyer = game.players[deal["from"]]
            can_counter = "counter" in actions
            if can_counter and game.random("bot") < 0.33:
                limit = game.trade_limit(buyer, deal["lot"])
                # случайная цена в допустимом диапазоне
                span = max(0, (limit - deal["price"]) // 10)
                if span > 0:
                    price = deal["price"] + 10 * (1 + int(game.random("bot") * span))
                else:
                    price = limit
                return {"type": "counter", "price": price}
            if game.random("bot") < 0.5:
                return {"type": "accept"}
            return {"type": "reject"}

        # фаза roll: собираем возможные действия
        choices = []
        for a in actions:
            if a in ("roll", "bail", "release", "end_turn"):
                choices.append({"type": a})
        # банковские действия (не в долг)
        bank = game.bank_options()
        for kind in ("mortgage", "redeem", "sell_building", "sell_group"):
            for lot in bank.get(kind, {}):
                choices.append({"type": kind, "lot": lot})
        if "build" in actions:
            for lot in game.developable(player):
                choices.append({"type": "build", "lot": lot})
        if "offer" in actions:
            for lot in game.sale_lots(player):
                limit = game.trade_limit(player, lot)
                if limit < 1:
                    continue
                price = min(limit, max(10, 10 * (1 + int(game.random("bot") * max(1, limit // 10)))))
                if game.trade_blocked(game.owners[lot], lot, price):
                    continue
                choices.append({"type": "offer", "lot": lot, "price": price})
        if "sell" in actions:
            buyers = [p for p in game.players if p != player and not p.out and p.cash > 0]
            for lot in game.own_sale_lots(player):
                buyer = self._pick(game, buyers)
                limit = game.trade_limit(buyer, lot)
                if limit < 1:
                    continue
                price = min(limit, max(10, 10 * (1 + int(game.random("bot") * max(1, limit // 10)))))
                if game.trade_blocked(player.id, lot, price, "sell", buyer.id):
                    continue
                choices.append({"type": "sell", "lot": lot, "buyer": buyer.id, "price": price})

        if not choices:
            return {"type": "roll"} if "roll" in actions else {"type": actions[0]}
        return self._pick(game, choices)
