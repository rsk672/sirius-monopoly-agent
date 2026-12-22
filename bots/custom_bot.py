"""Сильная стратегия без внешних библиотек.

Учитывает ликвидность, монополии, стройку, аукционы, встречные сделки,
залог/продажу построек и выгодную перепродажу заложенных объектов.
"""
from engine import BOARD, GROUPS, STATIONS, UTILITIES, ROUND_LIMIT

DICE_PROB = {2: 1/36, 3: 2/36, 4: 3/36, 5: 4/36, 6: 5/36, 7: 6/36,
             8: 5/36, 9: 4/36, 10: 3/36, 11: 2/36, 12: 1/36}
TAX_PRICE = {i: t.price for i, t in enumerate(BOARD) if t.kind == "tax"}


class CustomBot:
    def __init__(self, reserve=None):
        if reserve is not None and (type(reserve) is not int or reserve < 0):
            raise ValueError("Резерв должен быть целым числом от нуля.")
        self.reserve_floor = reserve or 0
        self._offer_memory = {}
        self._sell_memory = {}

    # ---------- базовая оценка позиции ----------

    def _group(self, tile):
        return GROUPS.get(tile.group, ())

    def _completes(self, game, owner_id, lot):
        tile = BOARD[lot]
        group = self._group(tile)
        return bool(group) and all(game.owners[j] == owner_id for j in group if j != lot)

    def _blocks_opponent(self, game, player_id, lot):
        tile = BOARD[lot]
        group = self._group(tile)
        if not group:
            return False
        for p in game.players:
            if p.id != player_id and not p.out and all(
                    game.owners[j] == p.id for j in group if j != lot):
                return True
        return False

    def _own_other_in_group(self, game, player_id, lot):
        tile = BOARD[lot]
        group = self._group(tile)
        return bool(group) and any(game.owners[j] == player_id for j in group if j != lot)

    def _expected_tile_rent(self, game, lot):
        tile = BOARD[lot]
        if game.owners[lot] < 0 or game.mortgaged[lot]:
            return 0
        if tile.kind == "utility":
            count = sum(game.owners[i] == game.owners[lot] for i in UTILITIES)
            return (10 if count == 2 else 4) * 7
        return game.rent(lot)

    def _reserve(self, game, player):
        """Наличные для защиты от следующего круга соперников."""
        n = len(BOARD)
        opponents = [p for p in game.players if p.id != player.id and not p.out]
        expected = 0.0
        for p in opponents:
            if p.jail:
                expected += 50 * 0.25
                continue
            for step, prob in DICE_PROB.items():
                target = (p.pos + step) % n
                owner = game.owners[target]
                if owner >= 0 and owner != player.id and not game.mortgaged[target]:
                    expected += prob * self._expected_tile_rent(game, target)
                if target in TAX_PRICE:
                    expected += prob * TAX_PRICE[target]
        worst = 0
        for i, owner in enumerate(game.owners):
            if owner >= 0 and owner != player.id and not game.mortgaged[i]:
                worst = max(worst, self._expected_tile_rent(game, i))
        for i in TAX_PRICE:
            worst = max(worst, TAX_PRICE[i])
        # Ремонт может прилететь из Шанса/Казны; учитываем часть риска.
        houses, hotels = game.buildings(player.id)
        repair_risk = 0.12 * (40 * houses + 115 * hotels) / 16
        reserve = expected * 1.25 + worst * 0.55 + 35 + repair_risk
        remaining = max(0, ROUND_LIMIT - game.round)
        if remaining <= 12:
            reserve *= 0.55
        return max(self.reserve_floor, int(reserve))

    def _spend_cap(self, game, player, strategic=False):
        reserve = self._reserve(game, player)
        if strategic:
            return max(0, player.cash - min(reserve, 100))
        return max(0, player.cash - reserve)

    def _landing_prob(self, game, lot, include_self=False):
        """Вероятность, что кто-то из соперников попадёт на клетку следующим ходом."""
        n = len(BOARD)
        total = 0.0
        for p in game.players:
            if p.out or p.jail or (p.id == game.actor.id and not include_self):
                continue
            for step, prob in DICE_PROB.items():
                if (p.pos + step) % n == lot:
                    total += prob
        return total

    # ---------- стройка и залог ----------

    def _pick_build(self, game, player):
        cap = self._spend_cap(game, player, strategic=False)
        best, best_score = None, 0.0
        for i in game.developable(player):
            tile = BOARD[i]
            if tile.build > cap:
                continue
            level = game.levels[i]
            before = tile.rents[level] if level else 2 * tile.base
            after = tile.rents[level + 1]
            marginal = after - before
            if marginal <= 0:
                continue
            hit = 0.02 + self._landing_prob(game, i)
            score = (marginal / max(1, tile.build)) * (0.45 + 18.0 * hit)
            # Дорогие группы дают больше будущей ренты.
            score *= 1.0 + max(tile.rents) / 8000.0
            if score > best_score:
                best, best_score = i, score
        return best

    def _redeem_candidate(self, game, player, only_complete=False, extra_safety=None):
        cap = self._spend_cap(game, player, strategic=False)
        options = game.bank_options().get("redeem", {})
        best, best_score = None, -1.0
        for i, cost in options.items():
            tile = BOARD[i]
            group = self._group(tile)
            complete = bool(group) and all(game.owners[j] == player.id for j in group)
            if only_complete and not complete:
                continue
            limit = cap
            if extra_safety is not None:
                limit = max(limit, player.cash - extra_safety)
            if cost > limit:
                continue
            restored = self._expected_tile_rent(game, i) if not game.mortgaged[i] else 0
            # Для заложенного участка rent() = 0; оцениваем потенциальную ренту.
            if restored == 0:
                if tile.kind == "lot":
                    restored = (2 * tile.base if complete else tile.base)
                elif tile.kind == "station":
                    count = sum(game.owners[j] == player.id for j in STATIONS)
                    restored = (25, 50, 100, 200)[max(0, count - 1)]
                else:
                    restored = 4 * 7
            score = (restored + tile.interest * 4) / max(1, cost)
            if complete:
                score += 10.0
            if self._blocks_opponent(game, player.id, i):
                score += 2.0
            if score > best_score:
                best, best_score = i, score
        return best

    def _mortgage_loss_score(self, game, player, lot, amount):
        tile = BOARD[lot]
        rent = self._expected_tile_rent(game, lot)
        if tile.kind == "lot":
            group = self._group(tile)
            complete = bool(group) and all(game.owners[j] == player.id for j in group)
            partial = any(game.owners[j] == player.id for j in group if j != lot)
            strategic = (250 if complete else 60 if partial else 0)
        else:
            strategic = 40 if self._blocks_opponent(game, player.id, lot) else 0
        horizon = max(1, min(14, ROUND_LIMIT - game.round + 1)) / 8.0
        loss = tile.interest + rent * horizon + strategic
        return loss / max(1, amount)

    def _sell_building_loss_score(self, game, player, lot, amount):
        tile = BOARD[lot]
        level = game.levels[lot]
        if level <= 0:
            return 1e9
        if level == 1:
            before = tile.rents[1]
            after = 2 * tile.base
        else:
            before = tile.rents[level]
            after = tile.rents[level - 1]
        rent_loss = max(0, before - after)
        capital_loss = tile.build // 2
        horizon = max(1, min(14, ROUND_LIMIT - game.round + 1)) / 8.0
        loss = capital_loss + rent_loss * horizon
        if game.levels[lot] == 5:
            loss += 40  # потеря отеля и возврат домов
        return loss / max(1, amount)

    def _debt_action(self, game, player):
        options = game.bank_options()
        best, best_score = None, 1e18
        for kind in ("mortgage", "sell_building", "sell_group"):
            for lot, amount in options.get(kind, {}).items():
                if kind == "mortgage":
                    score = self._mortgage_loss_score(game, player, lot, amount)
                elif kind == "sell_building":
                    score = self._sell_building_loss_score(game, player, lot, amount)
                else:
                    # Продажа всего района: оцениваем как сумму потерь построек.
                    group = self._group(BOARD[lot])
                    capital = sum(game.levels[j] * (BOARD[j].build // 2) for j in group)
                    score = (capital + 200) / max(1, amount)
                if score < best_score:
                    best, best_score = (kind, lot), score
        if best is not None:
            return {"type": best[0], "lot": best[1]}
        return None

    # ---------- оценка сделок ----------

    def _max_buy_price(self, game, player, lot):
        tile = BOARD[lot]
        nominal = tile.price
        if nominal <= 0:
            return 0
        completes = self._completes(game, player.id, lot)
        blocks = self._blocks_opponent(game, player.id, lot)
        own_other = self._own_other_in_group(game, player.id, lot)
        if completes and tile.kind == "lot":
            max_rent = max(tile.rents) if tile.rents else tile.base
            mult = 1.65 + min(0.75, max_rent / 2800.0)
            cap = self._spend_cap(game, player, strategic=True)
        elif blocks:
            mult = 1.35
            cap = self._spend_cap(game, player, strategic=True)
        elif own_other and tile.kind == "lot":
            mult = 1.18
            cap = self._spend_cap(game, player, strategic=False)
        elif tile.kind == "station":
            owned = sum(game.owners[i] == player.id for i in STATIONS)
            mult = 1.25 if owned else 0.95
            cap = self._spend_cap(game, player, strategic=False)
        elif tile.kind == "utility":
            owned = sum(game.owners[i] == player.id for i in UTILITIES)
            mult = 1.15 if owned else 0.85
            cap = self._spend_cap(game, player, strategic=False)
        else:
            mult = 1.0
            cap = self._spend_cap(game, player, strategic=False)
        if game.mortgaged[lot]:
            # Заложенный объект требует ещё процентов и не даёт ренты.
            max_price = min(int(nominal * mult), cap)
            max_price -= tile.interest
            return max(0, max_price)
        return max(0, min(int(nominal * mult), cap, player.cash))

    def _reply_action(self, game, player, actions):
        deal = game.trade
        lot = deal["lot"]
        tile = BOARD[lot]
        price = deal["price"]
        nominal = tile.price
        countered = bool(deal.get("countered"))

        if not countered:
            # Мы продавец и получили предложение.
            buyer = game.players[deal["from"]]
            buyer_wants = self._completes(game, buyer.id, lot)
            our_monopoly = bool(self._group(tile)) and all(
                game.owners[j] == player.id for j in self._group(tile))
            if our_monopoly:
                min_accept = int(nominal * 2.4) + 50
            elif buyer_wants:
                min_accept = int(nominal * 1.32)
            elif game.mortgaged[lot]:
                # Продажа заложенного по номиналу выгодна: снимается долг.
                min_accept = max(1, int(nominal * 0.85))
            else:
                min_accept = nominal
            if price >= min_accept:
                return {"type": "accept"}
            if "counter" in actions:
                buyer_limit = game.trade_limit(buyer, lot)
                target = min(buyer_limit, min_accept)
                if target > price:
                    return {"type": "counter", "price": int(target)}
            return {"type": "reject"}

        # Мы покупатель: отвечаем на встречную цену или предложение о продаже.
        max_price = self._max_buy_price(game, player, lot)
        if game.mortgaged[lot]:
            max_price = min(max_price, max(0, player.cash - tile.interest))
        else:
            max_price = min(max_price, player.cash)
        if price <= max_price:
            return {"type": "accept"}
        return {"type": "reject"}

    # ---------- инициативные сделки ----------

    def _offer_priority(self, game, player, lot):
        tile = BOARD[lot]
        if self._completes(game, player.id, lot):
            max_rent = max(tile.rents) if tile.rents else tile.base
            return 10000 + max_rent
        if self._blocks_opponent(game, player.id, lot):
            return 6000 + tile.base
        if self._own_other_in_group(game, player.id, lot):
            return 4000 + tile.base
        if tile.kind == "station":
            return 2500 + 100 * sum(game.owners[i] == player.id for i in STATIONS)
        if tile.kind == "utility":
            return 1800 + 100 * sum(game.owners[i] == player.id for i in UTILITIES)
        return 0

    def _pick_offer(self, game, player):
        key = (game.round, player.id)
        memory = self._offer_memory.setdefault(key, set())
        # Не копим память по старым раундам.
        if len(self._offer_memory) > 32:
            self._offer_memory = {key: memory}
        candidates = []
        for lot in game.sale_lots(player):
            if lot in memory:
                continue
            priority = self._offer_priority(game, player, lot)
            if priority <= 0:
                continue
            tile = BOARD[lot]
            limit = game.trade_limit(player, lot)
            if limit < 1:
                continue
            completes = self._completes(game, player.id, lot)
            cap = self._spend_cap(game, player, strategic=completes)
            if cap < 1:
                continue
            price = min(tile.price, limit, cap)
            if price < 1:
                continue
            candidates.append((priority, lot, price))
        if not candidates:
            return None
        candidates.sort(reverse=True)
        _, lot, price = candidates[0]
        memory.add(lot)
        return {"type": "offer", "lot": lot, "price": int(price)}

    def _pick_sell(self, game, player):
        key = (game.round, player.id)
        memory = self._sell_memory.setdefault(key, set())
        if len(self._sell_memory) > 32:
            self._sell_memory = {key: memory}
        buyers = [p for p in game.players if p.id != player.id and not p.out and p.cash > 0]
        if not buyers:
            return None
        reserve = self._reserve(game, player)
        need_cash = player.cash < reserve * 0.8
        candidates = []
        for lot in game.own_sale_lots(player):
            tile = BOARD[lot]
            mortgaged = game.mortgaged[lot]
            group = self._group(tile)
            complete = bool(group) and all(game.owners[j] == player.id for j in group)
            blocks = self._blocks_opponent(game, player.id, lot)
            if complete or (blocks and not mortgaged):
                continue
            # Заложенный объект продаём даже без нужды: это убирает долг.
            if not mortgaged and not need_cash:
                continue
            # Не отдаём монополию сопернику, если объект не заложен.
            if mortgaged:
                priority = 500 + (200 if not group else 0)
            else:
                priority = 100 - tile.base
            for buyer in buyers:
                if (lot, buyer.id) in memory:
                    continue
                if self._completes(game, buyer.id, lot):
                    continue  # не дарим сопернику монополию
                limit = game.trade_limit(buyer, lot)
                if limit < 1:
                    continue
                desired = tile.price if mortgaged else int(tile.price * 0.95)
                price = min(desired, limit)
                if price < 1:
                    continue
                if mortgaged and price < max(1, tile.mortgage // 2):
                    continue
                # Предпочитаем платёжеспособного покупателя.
                candidates.append((priority, buyer.cash, lot, buyer.id, int(price)))
        if not candidates:
            return None
        candidates.sort(reverse=True)
        _, _, lot, buyer_id, price = candidates[0]
        memory.add((lot, buyer_id))
        return {"type": "sell", "lot": lot, "buyer": buyer_id, "price": price}

    # ---------- аукцион ----------

    def _auction_action(self, game, player):
        auction = game.auction
        lot_idx = auction["lot"]
        tile = BOARD[lot_idx]
        bid = auction["bid"]
        next_bid = bid + 10
        nominal = tile.price
        completes = self._completes(game, player.id, lot_idx)
        blocks = self._blocks_opponent(game, player.id, lot_idx)
        own_other = self._own_other_in_group(game, player.id, lot_idx)
        if completes and tile.kind == "lot":
            max_rent = max(tile.rents) if tile.rents else tile.base
            mult = 1.7 + min(0.8, max_rent / 2600.0)
            cap = self._spend_cap(game, player, strategic=True)
        elif blocks:
            mult, cap = 1.35, self._spend_cap(game, player, strategic=True)
        elif own_other:
            mult, cap = 1.18, self._spend_cap(game, player, strategic=False)
        elif tile.kind == "station":
            owned = sum(game.owners[i] == player.id for i in STATIONS)
            mult, cap = (1.25 if owned else 0.95), self._spend_cap(game, player, strategic=False)
        elif tile.kind == "utility":
            owned = sum(game.owners[i] == player.id for i in UTILITIES)
            mult, cap = (1.15 if owned else 0.85), self._spend_cap(game, player, strategic=False)
        else:
            mult, cap = 1.0, self._spend_cap(game, player, strategic=False)
        max_bid = min(int(nominal * mult), cap, player.cash)
        if game.mortgaged[lot_idx]:
            max_bid -= tile.interest
        if max_bid < next_bid:
            return {"type": "pass"}
        amount = min(next_bid, max_bid)
        if amount <= bid or amount > player.cash:
            return {"type": "pass"}
        return {"type": "bid", "amount": int(amount)}

    # ---------- основной выбор ----------

    def choose_action(self, game):
        player = game.actor
        actions = game.actions()

        if game.phase == "end":
            return {"type": "roll"} if "roll" in actions else ({"type": actions[0]} if actions else {"type": "roll"})

        if game.phase == "debt":
            action = self._debt_action(game, player)
            if action is not None:
                return action
            return {"type": actions[0]} if actions else {"type": "roll"}

        if game.phase == "transfer":
            lot = game.trade["lot"]
            tile = BOARD[lot]
            cost = tile.mortgage + tile.interest
            complete = self._completes(game, player.id, lot)
            reserve = self._reserve(game, player)
            affordable = cost <= player.cash - (min(reserve, 60) if complete else reserve * 0.5)
            if "redeem" in actions and cost <= player.cash and affordable:
                return {"type": "redeem", "lot": lot}
            return {"type": "keep_mortgage"}

        if game.phase == "buy":
            pos = player.pos
            tile = BOARD[pos]
            completes = self._completes(game, player.id, pos)
            if "buy" in actions:
                reserve = self._reserve(game, player)
                blocks = self._blocks_opponent(game, player.id, pos)
                if completes and player.cash >= tile.price:
                    return {"type": "buy"}
                if blocks and player.cash - tile.price >= min(reserve, 120):
                    return {"type": "buy"}
                if tile.price <= player.cash - reserve:
                    return {"type": "buy"}
                if game.round >= ROUND_LIMIT - 8 and player.cash >= tile.price:
                    return {"type": "buy"}
            elif completes and player.cash < tile.price:
                # Можно заложить лишнее имущество, чтобы забрать монопольный участок.
                options = game.bank_options().get("mortgage", {})
                if options:
                    lot = min(options, key=lambda i: self._mortgage_loss_score(
                        game, player, i, options[i]))
                    # Залог должен помочь закрыть нехватку.
                    if player.cash + options[lot] >= tile.price:
                        return {"type": "mortgage", "lot": lot}
            if "auction" in actions:
                return {"type": "auction"}
            return {"type": actions[0]} if actions else {"type": "roll"}

        if game.phase == "auction":
            return self._auction_action(game, player)

        if game.phase == "reply":
            return self._reply_action(game, player, actions)

        # Фаза броска.
        if player.jail:
            if "release" in actions:
                return {"type": "release"}
            reserve = self._reserve(game, player)
            if "bail" in actions and player.cash - 50 >= max(20, min(reserve * 0.5, 150)):
                return {"type": "bail"}
            if "roll" in actions:
                return {"type": "roll"}

        # Снимаем залог с монопольного района, чтобы он снова приносил ренту.
        lot = self._redeem_candidate(game, player, only_complete=True, extra_safety=40)
        if lot is not None and "redeem" in actions:
            return {"type": "redeem", "lot": lot}

        # Сначала пытаемся завершить/заблокировать монополию, пока есть деньги.
        if "offer" in actions:
            offer = self._pick_offer(game, player)
            if offer is not None:
                return offer

        # Продаём ненужные заложенные объекты, чтобы убрать долг и получить кэш.
        if "sell" in actions:
            sell = self._pick_sell(game, player)
            if sell is not None:
                return sell

        if "build" in actions:
            lot = self._pick_build(game, player)
            if lot is not None:
                return {"type": "build", "lot": lot}

        if "redeem" in actions:
            lot = self._redeem_candidate(game, player, only_complete=False)
            if lot is not None:
                return {"type": "redeem", "lot": lot}

        if "offer" in actions:
            offer = self._pick_offer(game, player)
            if offer is not None:
                return offer

        if "sell" in actions:
            sell = self._pick_sell(game, player)
            if sell is not None:
                return sell

        if "roll" in actions:
            return {"type": "roll"}
        return {"type": actions[0]} if actions else {"type": "roll"}
