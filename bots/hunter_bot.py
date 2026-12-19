"""Охотник: после 20 раундов выбирает жертву (минимальный капитал) и мешает ей."""
from engine import BOARD, GROUPS


class HunterBot:
    HUNT_ROUND = 20

    def __init__(self, reserve=0):
        if type(reserve) is not int or reserve < 0:
            raise ValueError("Резерв должен быть целым числом от нуля.")
        self.reserve = reserve

    def _victim(self, game, player):
        # После 20-го раунда выбираем жертву — живого соперника с минимальным капиталом.
        if game.round <= self.HUNT_ROUND:
            return None
        others = [p for p in game.players if p.id != player.id and not p.out]
        if not others:
            return None
        return min(others, key=lambda p: (game.worth(p), p.id))

    def _victim_key_lots(self, game, victim):
        # Клетки, которых не хватает жертве до монополии (в цветовой группе не хватает ровно 1).
        if victim is None:
            return set()
        lots = set()
        for members in GROUPS.values():
            owned_by_victim = [i for i in members if game.owners[i] == victim.id]
            missing = [i for i in members if game.owners[i] != victim.id]
            if owned_by_victim and len(missing) == 1:
                lots.add(missing[0])
        return lots

    def _is_victim(self, game, player, other_id):
        victim = self._victim(game, player)
        return victim is not None and other_id == victim.id

    def choose_action(self, game):
        player = game.actor
        budget = player.cash - self.reserve
        actions = game.actions()
        victim = self._victim(game, player)
        key_lots = self._victim_key_lots(game, victim)

        if game.phase == "debt":
            options = game.bank_options()
            for kind in ("mortgage", "sell_building", "sell_group"):
                if options[kind]:
                    # Сначала продаём/закладываем то, что не блокирует жертву.
                    safe = [i for i in options[kind] if i not in key_lots]
                    pool = safe or list(options[kind].keys())
                    lot = min(pool, key=lambda i: game.rent(i) / options[kind][i])
                    return {"type": kind, "lot": lot}
            for kind in ("mortgage", "sell_building", "sell_group", "redeem"):
                opts = options.get(kind, {})
                if opts:
                    lot = next(iter(opts))
                    return {"type": kind, "lot": lot}
            return {"type": actions[0]}

        if game.phase == "transfer":
            lot = game.trade["lot"]
            tile = BOARD[lot]
            if tile.mortgage + tile.interest <= budget:
                return {"type": "redeem", "lot": lot}
            return {"type": "keep_mortgage"}

        if game.phase == "buy":
            lot = BOARD[player.pos]
            is_key = player.pos in key_lots
            if "buy" in actions and (lot.price <= budget or (is_key and player.cash >= lot.price)):
                return {"type": "buy"}
            return {"type": "auction"}

        if game.phase == "auction":
            lot_idx = game.auction["lot"]
            lot = BOARD[lot_idx]
            next_bid = game.auction["bid"] + 10
            is_key = lot_idx in key_lots
            # За ключевую для жертвы клетку готовы платить выше номинала.
            cap = int(lot.price * 1.5) if is_key else lot.price
            max_pay = player.cash if is_key else budget
            if next_bid <= cap and next_bid <= max_pay:
                return {"type": "bid"}
            return {"type": "pass"}

        if game.phase == "reply":
            return self._reply(game, player, budget, victim, key_lots)

        # Обычный ход (roll phase): стройка, выкуп, сделки.
        if "build" in actions:
            lot = self._find_build(game, player, budget)
            if lot is not None:
                return {"type": "build", "lot": lot}

        for lot, cost in game.bank_options()["redeem"].items():
            if cost <= budget:
                return {"type": "redeem", "lot": lot}

        # Покупаем у других ключевые для жертвы клетки (не у жертвы).
        if "offer" in actions:
            offer = self._find_offer(game, player, budget, victim, key_lots)
            if offer is not None:
                return offer

        if "roll" in actions:
            return {"type": "roll"}
        if "end_turn" in actions:
            return {"type": "end_turn"}
        return {"type": actions[0]}

    def _find_build(self, game, player, budget):
        # Строим на своих монополиях, если остаётся резерв.
        best = None
        for index in game.developable(player):
            tile = BOARD[index]
            if player.cash - tile.build < self.reserve:
                continue
            if best is None or tile.base > BOARD[best].base:
                best = index
        return best

    def _find_offer(self, game, player, budget, victim, key_lots):
        # 1) Приоритет: ключевые для жертвы клетки, принадлежащие НЕ жертве.
        for index in game.sale_lots(player):
            if index not in key_lots:
                continue
            owner = game.owners[index]
            if victim is not None and owner == victim.id:
                continue  # с жертвой не торгуем
            tile = BOARD[index]
            price = tile.price
            if price <= budget:
                return {"type": "offer", "lot": index, "price": price}

        # 2) Обычная выгодная сделка: добираем свою монополию (не у жертвы).
        for index in game.sale_lots(player):
            tile = BOARD[index]
            owner = game.owners[index]
            if victim is not None and owner == victim.id:
                continue
            group = GROUPS.get(tile.group, ())
            if not group or not all(game.owners[j] == player.id for j in group if j != index):
                continue
            if budget < tile.price:
                continue
            return {"type": "offer", "lot": index, "price": tile.price}
        return None

    def _reply(self, game, player, budget, victim, key_lots):
        deal = game.trade
        lot_index = deal["lot"]
        lot = BOARD[lot_index]
        price = deal["price"]
        nominal = lot.price
        group = GROUPS.get(lot.group, ())

        def completes_monopoly(owner_id):
            return bool(group) and all(game.owners[j] == owner_id for j in group if j != lot_index)

        if not deal.get("countered"):
            # Нам предлагают купить наш участок (мы продавец).
            buyer_id = deal["from"]
            if self._is_victim(game, player, buyer_id):
                return {"type": "reject"}  # с жертвой сделки не делаем

            buyer = game.players[buyer_id]
            buyer_wants_monopoly = completes_monopoly(buyer_id)
            limit = game.trade_limit(buyer, lot_index)
            if price >= nominal:
                # Нормальная сделка: хорошую цену принимаем.
                if buyer_wants_monopoly and limit > price:
                    target = min(int(nominal * 1.3), limit)
                    if target > price:
                        return {"type": "counter", "price": target}
                return {"type": "accept"}
            # Низкая цена — можно поторговаться.
            if buyer_wants_monopoly:
                target = min(int(nominal * 1.3), limit)
            else:
                target = min(nominal, limit)
            if target > price:
                return {"type": "counter", "price": target}
            return {"type": "reject"}

        # Нам ответили встречной ценой (мы покупатель).
        seller_id = deal["to"]
        if self._is_victim(game, player, seller_id):
            return {"type": "reject"}  # с жертвой сделки не делаем

        is_key = lot_index in key_lots
        we_want_monopoly = completes_monopoly(player.id)
        if is_key:
            max_price = min(int(nominal * 1.5), player.cash)  # за блок жертвы готовы переплатить
        elif we_want_monopoly:
            max_price = min(int(nominal * 1.4), budget)
        else:
            max_price = min(nominal, budget)
        if price <= max_price:
            return {"type": "accept"}
        return {"type": "reject"}
