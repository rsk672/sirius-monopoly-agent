"""Умная стратегия: динамический резерв, монополии, торговля с премиями.

Что умеет:
- Динамический резерв: пересчитывает резерв каждый ход (ожидаемая рента/налоги + буфер на плохой бросок), в поздней игре (round >= 26) снижает вдвое.
- Покупка: покупает участок, если цена <= бюджета (наличные - динамический резерв), иначе аукцион.
- Аукцион: торгуется до номинала; за участок, завершающий свою монополию, готов платить до 130% номинала.
- Долг: закрывает через банк, выбирая наименее убыточный вариант; есть fallback на любое доступное банковское действие.
- Залог после сделки (`transfer`): выкупает при наличии бюджета, иначе `keep_mortgage`.
- Стройка: выбирает доступный участок с лучшим ROI (максимальный `base`) в пределах бюджета.
- Торговля: предлагает купить участок, который завершит свою монополию, по номиналу (с учётом бюджета и `trade_limit`).
- Ответ на сделку: как продавец учитывает `trade_limit` и может контрить с премией 30% для покупателя, собирающего монополию; как покупатель принимает встречную цену до номинала или до 140% номинала, если участок завершает свою монополию.
- Перед броском: стройка -> выкуп залогов -> сделка для монополии -> `roll`.
"""
from engine import BOARD, GROUPS


class SmartBot:
    COUNTER_PREMIUM = 1.3       # Наценка при контрпредложении монопольного участка.
    MONOPOLY_BUY_PREMIUM = 1.4  # Максимум за участок, завершающий нашу монополию.
    TAX = 65                    # Налог с клетки tax (литерал в engine._roll).

    def __init__(self, reserve=None):
        # reserve принимаем ради формы старта (bot_params может содержать его),
        # но не используем: резерв пересчитывается каждый ход в _reserve().
        pass

    def _reserve(self, game, player):
        """Сколько наличных держать, чтобы пережить следующий бросок.

        Складываем:
          * ожидаемый отток до следующего решения — средняя рента по всем
            чужим участкам × число чужих ходов + ожидаемый налог;
          * буфер на один «плохой» бросок — максимум из налога и худшей ренты.
        В late game режем вдвое: кэш уже менее ценен, чем монополии и дома.
        """
        n = len(BOARD)
        opp_rents = [game.rent(i) for i, o in enumerate(game.owners)
                     if o >= 0 and o != player.id]
        avg_rent = sum(opp_rents) / n
        max_rent = max(opp_rents, default=0)
        turns = max(1, sum(1 for p in game.players if not p.out) - 1)
        outflow = (avg_rent + 2 * self.TAX / n) * turns
        buffer = max(self.TAX, max_rent)
        r = outflow + buffer
        if game.round >= 26:
            r *= 0.5
        return int(r)

    def choose_action(self, game):
        player = game.actor
        budget = player.cash - self._reserve(game, player)
        actions = game.actions()

        if game.phase == "debt":
            options = game.bank_options()
            for kind in ("mortgage", "sell_building", "sell_group"):
                if options[kind]:
                    lot = min(options[kind], key=lambda i: game.rent(i) / options[kind][i])
                    return {"type": kind, "lot": lot}
            # Фолбэк: выбрать первое доступное банковское действие.
            for kind in ("mortgage", "sell_building", "sell_group", "redeem"):
                if options.get(kind):
                    lot = next(iter(options[kind]))
                    return {"type": kind, "lot": lot}
            return {"type": actions[0]} if actions else {"type": "roll"}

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
            return self._auction(game, player, budget)

        if game.phase == "reply":
            return self._reply(game, player, budget)

        if "build" in actions:
            lot = self._pick_build(game, player, budget)
            if lot is not None:
                return {"type": "build", "lot": lot}
        for lot, cost in game.bank_options()["redeem"].items():
            if cost <= budget:
                return {"type": "redeem", "lot": lot}
        if "offer" in actions:
            offer = self._pick_offer(game, player, budget)
            if offer is not None:
                return offer
        if "roll" in actions:
            return {"type": "roll"}
        if "end_turn" in actions:
            return {"type": "end_turn"}
        return {"type": actions[0]}

    def _auction(self, game, player, budget):
        auction = game.auction
        lot = BOARD[auction["lot"]]
        next_bid = auction["bid"] + 10
        group = GROUPS.get(lot.group, ())
        mate_owned = bool(group) and all(game.owners[j] == player.id for j in group if j != auction["lot"])
        cap = int(lot.price * (1.3 if mate_owned else 1.0))
        if next_bid <= cap and next_bid <= budget:
            return {"type": "bid"}
        return {"type": "pass"}

    def _pick_build(self, game, player, budget):
        candidates = game.developable(player)
        if not candidates:
            return None
        affordable = [i for i in candidates if BOARD[i].build <= budget]
        if not affordable:
            return None
        # Лучший ROI — у дорогих групп (выше base).
        return max(affordable, key=lambda i: BOARD[i].base)

    def _pick_offer(self, game, player, budget):
        for index in game.sale_lots(player):
            tile = BOARD[index]
            group = GROUPS.get(tile.group, ())
            if not group or not all(game.owners[j] == player.id for j in group if j != index):
                continue  # Монополия не сложится.
            if tile.price > min(budget, game.trade_limit(player, index)):
                continue
            if game.trade_blocked(game.owners[index], index, tile.price):
                continue
            return {"type": "offer", "lot": index, "price": tile.price}
        return None

    def _reply(self, game, player, budget):
        deal = game.trade
        lot_index = deal["lot"]
        lot = BOARD[lot_index]
        price = deal["price"]
        nominal = lot.price
        group = GROUPS.get(lot.group, ())

        def completes_monopoly(owner_id):
            return bool(group) and all(game.owners[j] == owner_id for j in group if j != lot_index)

        if not deal.get("countered"):
            # Мы — продавец.
            buyer = game.players[deal["from"]]
            buyer_wants_monopoly = completes_monopoly(buyer.id)

            # За заложенный участок покупателю ещё предстоит заплатить проценты.
            wanted = int(nominal * self.COUNTER_PREMIUM) if buyer_wants_monopoly else nominal
            target = min(wanted, game.trade_limit(buyer, lot_index))
            if target > price:
                return {"type": "counter", "price": target}
            return {"type": "accept" if price >= nominal else "reject"}

        # Мы — покупатель, получили встречную цену.
        we_want_monopoly = completes_monopoly(player.id)
        multiplier = (self.MONOPOLY_BUY_PREMIUM if we_want_monopoly else 1.0)
        max_price = min(int(nominal * multiplier), budget)
        if price <= max_price:
            return {"type": "accept"}
        return {"type": "reject"}
