"""Охотник: после 20 раундов выбирает жертву (минимальный капитал) и мешает ей.

Что умеет:
- Держит денежный резерв (`reserve`) для покупок, аукционов, стройки и сделок.
- Выбор жертвы: после 20 раунда (`round > 20`) выбирает живого соперника с минимальным капиталом (`game.worth`); до этого действует как обычная экономическая стратегия.
- Смена жертвы: жертва фиксируется. Каждые 10 раундов пересматривается: если текущая жертва в 1.5 раза богаче самого бедного соперника (кроме нас), переключается на самого бедного. Если жертва выбыла, новая выбирается сразу.
- Ключевые клетки жертвы: участки, которых жертве не хватает ровно до 1 клетки в цветовой группе для монополии.
- Покупка: по обычному правилу с резервом; ключевую для жертвы клетку готов купить в пределах наличных даже без резерва.
- Аукцион: за ключевую для жертвы клетку торгуется до 150% номинала (в пределах наличных), за обычную — до номинала в рамках бюджета.
- Долг: закрывает через банк, стараясь сначала не трогать ключевые для жертвы клетки.
- Залог после сделки (`transfer`): выкупает при наличии бюджета, иначе `keep_mortgage`.
- Стройка: строит на своих монополиях с приоритетом более доходных (`base`), сохраняя резерв.
- Торговля: приоритетно пытается купить ключевую для жертвы клетку у НЕ жертвы; также может добрать свою монополию у НЕ жертвы. С жертвой сделки не предлагает.
- Ответ на сделку: с жертвой всегда отклоняет. С остальными торгуется нормально (учитывает `trade_limit`); на встречную цену за ключевую клетку готов платить до 150% номинала, за свою монополию — до 140%.
- Перед броском: стройка -> выкуп залогов -> попытка сделки -> `roll`.
"""
from engine import BOARD, GROUPS

DEFAULT_RESERVE = 0


class HunterBot:
    HUNT_ROUND = 20
    REPICK_ROUNDS = 10
    RICH_RATIO = 1.5

    def __init__(self, reserve=DEFAULT_RESERVE):
        if type(reserve) is not int or reserve < 0:
            raise ValueError("?????? ?????? ???? ????? ?????? ?? ????.")
        self.reserve = reserve
        self.victim_id = None
        self._victim_pick_round = None

    def _victim(self, game, player):
        # ????? 20-?? ?????? ???????? ?????? ? ?????? ????????? ? ??????????? ?????????.
        if game.round <= self.HUNT_ROUND:
            self.victim_id = None
            self._victim_pick_round = None
            return None

        others = [p for p in game.players if p.id != player.id and not p.out]
        if not others:
            self.victim_id = None
            self._victim_pick_round = None
            return None

        poorest = min(others, key=lambda p: (game.worth(p), p.id))
        current = next((p for p in others if p.id == self.victim_id), None)

        # ???? ?????? ??? ?? ??????? ??? ?????? ? ????? ?????? ??????? ?????.
        if current is None:
            self.victim_id = poorest.id
            self._victim_pick_round = game.round
            return poorest

        # ?????????????? ?????? ?????? 10 ???????.
        if self._victim_pick_round is None or game.round - self._victim_pick_round >= self.REPICK_ROUNDS:
            victim_worth = game.worth(current)
            poorest_worth = game.worth(poorest)
            if poorest_worth > 0 and victim_worth >= poorest_worth * self.RICH_RATIO and poorest.id != current.id:
                self.victim_id = poorest.id
                current = poorest
            self._victim_pick_round = game.round

        return current

    def _victim_key_lots(self, game, victim):
        # ??????, ??????? ?? ??????? ?????? ?? ????????? (? ???????? ?????? ?? ??????? ????? 1).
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
                    # ??????? ???????/??????????? ??, ??? ?? ????????? ??????.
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
            # ?? ???????? ??? ?????? ?????? ?????? ??????? ???? ????????.
            cap = int(lot.price * 1.5) if is_key else lot.price
            max_pay = player.cash if is_key else budget
            if next_bid <= cap and next_bid <= max_pay:
                return {"type": "bid"}
            return {"type": "pass"}

        if game.phase == "reply":
            return self._reply(game, player, budget, victim, key_lots)

        # ??????? ??? (roll phase): ???????, ?????, ??????.
        if "build" in actions:
            lot = self._find_build(game, player, budget)
            if lot is not None:
                return {"type": "build", "lot": lot}

        for lot, cost in game.bank_options()["redeem"].items():
            if cost <= budget:
                return {"type": "redeem", "lot": lot}

        # ???????? ? ?????? ???????? ??? ?????? ?????? (?? ? ??????).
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
        # ?????? ?? ????? ??????????, ???? ???????? ??????.
        best = None
        for index in game.developable(player):
            tile = BOARD[index]
            if player.cash - tile.build < self.reserve:
                continue
            if best is None or tile.base > BOARD[best].base:
                best = index
        return best

    def _find_offer(self, game, player, budget, victim, key_lots):
        # 1) ?????????: ???????? ??? ?????? ??????, ????????????? ?? ??????.
        for index in game.sale_lots(player):
            if index not in key_lots:
                continue
            owner = game.owners[index]
            if victim is not None and owner == victim.id:
                continue  # ? ??????? ?? ???????
            tile = BOARD[index]
            price = tile.price
            if price > min(budget, game.trade_limit(player, index)):
                continue
            if game.trade_blocked(owner, index, price):
                continue
            return {"type": "offer", "lot": index, "price": price}

        # 2) ??????? ???????? ??????: ???????? ???? ????????? (?? ? ??????).
        for index in game.sale_lots(player):
            tile = BOARD[index]
            owner = game.owners[index]
            if victim is not None and owner == victim.id:
                continue
            group = GROUPS.get(tile.group, ())
            if not group or not all(game.owners[j] == player.id for j in group if j != index):
                continue
            if tile.price > min(budget, game.trade_limit(player, index)):
                continue
            if game.trade_blocked(owner, index, tile.price):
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
            # ??? ?????????? ?????? ??? ??????? (?? ????????).
            buyer_id = deal["from"]
            if victim is not None and buyer_id == victim.id:
                return {"type": "reject"}  # ? ??????? ?????? ?? ??????

            buyer = game.players[buyer_id]
            buyer_wants_monopoly = completes_monopoly(buyer_id)
            limit = game.trade_limit(buyer, lot_index)
            if price >= nominal:
                # ?????????? ??????: ??????? ???? ?????????.
                if buyer_wants_monopoly and limit > price:
                    target = min(int(nominal * 1.3), limit)
                    if target > price:
                        return {"type": "counter", "price": target}
                return {"type": "accept"}
            # ?????? ???? ? ????? ?????????????.
            if buyer_wants_monopoly:
                target = min(int(nominal * 1.3), limit)
            else:
                target = min(nominal, limit)
            if target > price:
                return {"type": "counter", "price": target}
            return {"type": "reject"}

        # ??? ???????? ????????? ????? (?? ??????????).
        seller_id = deal["to"]
        if victim is not None and seller_id == victim.id:
            return {"type": "reject"}  # ? ??????? ?????? ?? ??????

        is_key = lot_index in key_lots
        we_want_monopoly = completes_monopoly(player.id)
        if is_key:
            max_price = min(int(nominal * 1.5), player.cash)  # ?? ???? ?????? ?????? ???????????
        elif we_want_monopoly:
            max_price = min(int(nominal * 1.4), budget)
        else:
            max_price = min(nominal, budget)
        if price <= max_price:
            return {"type": "accept"}
        return {"type": "reject"}
