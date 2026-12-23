"""Опытный бот: агрессивная скупка, аукционы, торговля, стройка и залоги.

Что умеет:
- Покупка: агрессивно покупает почти каждый доступный участок (сохраняя небольшой резерв), чтобы собственность не доставалась соперникам.
- Аукцион: перебивает ставку минимальным шагом; за ключевые лоты (завершение/блокировка монополии) готов торговаться выше номинала, иначе пасует при завышенной цене.
- Торговля: целенаправленно выкупает недостающий участок для своей монополии (не делает широкие невыгодные обмены); учитывает лимиты сделки.
- Стройка: строит домами «волнами» с максимальной отдачей на вложенный доллар, доводя районы до 3–4 домов и создавая дефицит домов в банке; отели строит, когда это выгодно.
- Долг/ликвидность: при нехватке денег закладывает в первую очередь одиночные менее полезные участки; выкупает залоги при возможности.
- Тюрьма: в опасной фазе предпочитает сидеть в тюрьме, а когда на поле много свободной собственности — выходит раньше.
- Сделки/ответы: оценивает выгоду сделки для своей монополии и блокировки соперников, использует контрпредложения в допустимых пределах.

Примечание:
- Стратегия основана на классических советах по «Монополии» и адаптирована под движок проекта.
"""
from engine import BOARD, GROUPS, STATIONS, UTILITIES

DEFAULT_RESERVE = 300


class ExperiencedBot:
    COUNTER_PREMIUM = 1.3       # Наценка продавца за завершение нашей монополии.
    MONOPOLY_REPLY_PREMIUM = 1.3
    TRADE_SURPLUS = 60          # Запас наличных сверх резерва для обычных сделок.

    # Ожидаемая частота попадания на клетки района (по мат. модели доски).
    GROUP_TRAFFIC = {
        0: 0.041, 1: 0.066, 2: 0.074, 3: 0.087,
        4: 0.082, 5: 0.076, 6: 0.073, 7: 0.046,
    }
    STATION_TRAFFIC = 0.027
    UTILITY_TRAFFIC = 0.027

    # Дорогий одиночный участок без нашей доли в районе не стоит перебивать
    # по любой цене: он связывает наличные, нужные для монополий.
    SINGLETON_BUY_LIMIT = 400
    SINGLETON_TRAFFIC_MIN = 0.07
    SINGLETON_AUCTION_MULT = 0.8
    OPTIONAL_TRADES = True
    BUYOUT_TWO_LOT = False
    USE_JAIL_EXIT = False

    def __init__(self, reserve=None):
        if reserve is None:
            reserve = DEFAULT_RESERVE
        if type(reserve) is not int or reserve < 0:
            raise ValueError("Резерв должен быть целым числом от нуля.")
        self.base_reserve = reserve
        self._offered = set()
        self._optional_offers = 0

    # --- общие оценки -----------------------------------------------------

    def _completes_monopoly(self, game, player, lot):
        tile = BOARD[lot]
        if tile.kind != "lot":
            return False
        group = GROUPS.get(tile.group, ())
        return bool(group) and all(game.owners[j] == player.id
                                   for j in group if j != lot)

    def _blocks_opponent_monopoly(self, game, player, lot):
        tile = BOARD[lot]
        if tile.kind != "lot":
            return False
        group = GROUPS.get(tile.group, ())
        if not group:
            return False
        for p in game.players:
            if p.id != player.id and not p.out:
                if all(game.owners[j] == p.id for j in group if j != lot):
                    return True
        return False

    def _owned_count(self, game, player, tile):
        if tile.kind == "station":
            group = STATIONS
        elif tile.kind == "utility":
            group = UTILITIES
        elif tile.kind == "lot":
            group = GROUPS.get(tile.group, ())
        else:
            return 0
        return sum(game.owners[j] == player.id for j in group)

    def _traffic(self, tile):
        if tile.kind == "station":
            return self.STATION_TRAFFIC
        if tile.kind == "utility":
            return self.UTILITY_TRAFFIC
        return self.GROUP_TRAFFIC.get(tile.group, 0.07)

    def _lot_traffic(self, tile):
        """Вероятность попасть именно на этот участок (а не на район)."""
        if tile.kind != "lot":
            return self._traffic(tile)
        group = GROUPS.get(tile.group, ())
        return self._traffic(tile) / max(1, len(group))

    def _reserve(self, game, player):
        """Небольшой запас на непредвиденную ренту, не мешающий стройке.

        Резерв не должен расти до размеров чужой ренты: иначе бот перестаёт
        строить и скупать участки и сам загоняет себя в проигрыш. Держим
        базовый резерв (если он передан) плюс подушку под самого опасного
        соперника, ограниченную сверху.
        """
        opp_rents = [game.rent(i) for i, o in enumerate(game.owners)
                     if o >= 0 and o != player.id]
        max_rent = max(opp_rents, default=0)
        cushion = min(150, max(50, max_rent // 4))
        return max(self.base_reserve, cushion)

    def _build_reserve(self, game, player):
        # Стройка важнее накопления. Против соперника с домами/отелями
        # строим максимально агрессивно (подушка 50 $ всё равно не спасёт
        # от ренты в 500-1000 $). Если же он совсем не застраивается, его
        # ренты малы — оставляем 50 $, чтобы не уходить в залог с мелочи.
        for p in game.players:
            if p.id == player.id or p.out:
                continue
            for inds in GROUPS.values():
                if all(game.owners[j] == p.id for j in inds) and any(
                        game.levels[j] > 0 for j in inds):
                    return 0
        return 50

    def _max_bid(self, game, player, lot):
        """Максимальная ставка на аукционе, которую оправдывает лот."""
        tile = BOARD[lot]
        nominal = tile.price or 1
        if self._blocks_opponent_monopoly(game, player, lot):
            return int(nominal * 1.5) + 20
        if self._completes_monopoly(game, player, lot):
            return int(nominal * 1.5) + 20
        if tile.kind == "lot":
            group = GROUPS.get(tile.group, ())
            ours = sum(game.owners[j] == player.id for j in group)
            if ours:
                return int(nominal * 1.25) + 10
            if (nominal > self.SINGLETON_BUY_LIMIT
                    and self._traffic(tile) < self.SINGLETON_TRAFFIC_MIN):
                return int(nominal * self.SINGLETON_AUCTION_MULT) + 10
            return nominal + 10
        if tile.kind in ("station", "utility"):
            ours = self._owned_count(game, player, tile)
            if ours:
                return int(nominal * 1.15) + 10
            return nominal + 10
        return nominal + 10

    # --- выбор действия ---------------------------------------------------

    def choose_action(self, game):
        player = game.actor
        actions = game.actions()
        if not actions:
            return {"type": "roll"}
        if game.phase == "debt":
            return self._debt(game, player, actions)
        if game.phase == "transfer":
            return self._transfer(game, player, actions)
        if game.phase == "buy":
            return self._buy_phase(game, player, actions)
        if game.phase == "auction":
            return self._auction(game, player)
        if game.phase == "reply":
            return self._reply(game, player, actions)
        return self._roll_phase(game, player, actions)

    def _roll_phase(self, game, player, actions):
        if game.trade_count == 0:
            self._offered.clear()
            self._optional_offers = 0
        reserve = self._reserve(game, player)

        # 1. Завершаем монополию: выкупаем последний участок у соперника.
        if "offer" in actions:
            action = self._offer_step(game, player, actions, reserve,
                                      want="urgent")
            if action is not None:
                return action

        # 2. Выкупаем залоги, без которых нельзя строить в собранной группе.
        if "redeem" in actions:
            lot = self._pick_redeem(game, player, min(reserve, 50),
                                    complete_only=True)
            if lot is not None:
                return {"type": "redeem", "lot": lot}

        # 3. (Тест: без ранней скупки вторых участков до стройки.)

        # 4. Строим дома/отели с максимальной отдачей на доллар.
        if "build" in actions:
            lot = self._pick_build(game, player, self._build_reserve(game, player))
            if lot is not None:
                return {"type": "build", "lot": lot}

        # 5. Выкупаем остальные залоги, если есть свободные деньги.
        if "redeem" in actions:
            lot = self._pick_redeem(game, player, reserve, complete_only=False)
            if lot is not None:
                return {"type": "redeem", "lot": lot}

        # 6. Докупаем участки своих районов и первые участки перспективных
        #    районов при явном избытке наличных.
        if "offer" in actions and self.OPTIONAL_TRADES:
            action = self._offer_step(game, player, actions, reserve,
                                      want="progress")
            if action is not None:
                return action

        # 7. Тюрьма: выходим, пока на доске есть что покупать, и сидим,
        #    когда соперник уже застроил опасные клетки.
        if player.jail > 0:
            return self._jail_decision(game, player, actions, reserve)
        return {"type": "roll"} if "roll" in actions else {"type": actions[0]}

    # --- торговля ---------------------------------------------------------

    def _offer_candidates(self, game, player):
        """Участки соперников, которые стоит выкупить, с приоритетом."""
        result = []
        for lot in game.sale_lots(player):
            if lot in self._offered or game.mortgaged[lot]:
                continue
            tile = BOARD[lot]
            nominal = tile.price or 1
            if nominal <= 0 or nominal > game.trade_limit(player, lot):
                continue
            # До перехода на резервного бота LLM могла уже предложить эту цену или выше.
            if game.trade_blocked(game.owners[lot], lot, nominal):
                continue
            completes = self._completes_monopoly(game, player, lot)
            blocks = self._blocks_opponent_monopoly(game, player, lot)
            if completes or blocks:
                priority = 100 if completes else 95
                # Чем дороже район и чем больше в нём наших участков,
                # тем выше ценность; для blocked-лота важна цена ошибки.
                if tile.kind == "lot":
                    priority += int(self._traffic(tile) * 100)
                result.append((priority, -nominal, lot, completes))
                continue
            if tile.kind == "lot":
                group = GROUPS.get(tile.group, ())
                ours = sum(game.owners[j] == player.id for j in group)
                traffic = self._traffic(tile)
                if ours == 0:
                    # Два-три участка у соперника: выкупаем его долю в
                    # маленькой группе, чтобы навсегда закрыть ему монополию
                    # (особенно тёмно-синяя пара с отелями по 1500-2000 $).
                    if len(group) == 2 and self.BUYOUT_TWO_LOT:
                        opp_has = any(game.owners[j] >= 0
                                      and game.owners[j] != player.id
                                      for j in group)
                        if opp_has:
                            result.append((92, -nominal, lot, completes))
                    continue
                # Свой район: докупаем недостающие участки. Приоритет выше
                # у оживлённых и дешёвых в застройке районов.
                priority = 70 + int(traffic * 100) + ours * 4
                if tile.build <= 100:
                    priority += 5
                result.append((priority, -nominal, lot, completes))
            elif tile.kind == "station":
                ours = sum(game.owners[j] == player.id for j in STATIONS)
                priority = (44 if ours == 0 else 58) + ours * 10
                result.append((priority, -nominal, lot, completes))
            elif tile.kind == "utility":
                ours = sum(game.owners[j] == player.id for j in UTILITIES)
                if ours == 0 and nominal > 150:
                    continue
                priority = (34 if ours == 0 else 45) + ours * 8
                result.append((priority, -nominal, lot, completes))
        result.sort(reverse=True)
        return result

    def _offer_step(self, game, player, actions, reserve, want):
        for priority, _, lot, completes in self._offer_candidates(game, player):
            nominal = BOARD[lot].price or 1
            if want == "urgent":
                if priority < 90:
                    continue
                # На завершение монополии продавец попросит наценку 1.3×.
                # Не предлагаем сделку, если после оплаты не останется
                # подушки на аренду/налог: иначе можно уйти в залог.
                if completes:
                    need = int(nominal * self.COUNTER_PREMIUM) + reserve
                else:
                    need = nominal + reserve
                if player.cash < need:
                    continue
                return self._remember_offer(lot, nominal)
            if priority >= 90:
                continue
            if player.cash - nominal < reserve + self.TRADE_SURPLUS:
                continue
            if priority < 60 and player.cash - nominal < reserve + 2 * self.TRADE_SURPLUS:
                continue
            if self._optional_offers >= 2:
                continue
            self._optional_offers += 1
            return self._remember_offer(lot, nominal)
        return None

    def _remember_offer(self, lot, price):
        self._offered.add(lot)
        return {"type": "offer", "lot": lot, "price": price}

    # --- стройка, залог, выкуп -------------------------------------------

    def _pick_build(self, game, player, reserve):
        candidates = game.developable(player)
        if not candidates:
            return None
        stock = game.stock()
        scored = []
        for lot in candidates:
            tile = BOARD[lot]
            level = game.levels[lot]
            if level + 1 >= len(tile.rents):
                continue
            if player.cash - tile.build < reserve:
                continue
            gain = tile.rents[level + 1] - game.rent(lot)
            if gain <= 0:
                continue
            traffic = self._lot_traffic(tile)
            score = gain * traffic / max(1, tile.build)

            if level == 4:
                # Отель даёт ренту 1000-2000 $ и возвращает 4 дома в банк.
                # Если свои дома тоже ждут освобождения, отель полезнее.
                score *= 1.15
                if stock["houses"] <= 3:
                    score *= 1.1
            else:
                # Сначала доводим участки до трёх домов: это резко поднимает
                # ренту и создаёт дефицит домов в банке.
                if level == 2:
                    score *= 1.08
                if level == 3:
                    score *= 1.12
                if stock["houses"] <= self.HOUSE_HOARD_LIMIT:
                    score *= 1.15
            scored.append((score, lot))
        if not scored:
            return None
        scored.sort(reverse=True)
        return scored[0][1]

    HOUSE_HOARD_LIMIT = 8

    def _pick_redeem(self, game, player, reserve, complete_only):
        options = game.bank_options().get("redeem", {})
        if not options:
            return None
        best, best_score = None, None
        for lot, cost in options.items():
            tile = BOARD[lot]
            group = GROUPS.get(tile.group, ())
            complete = (tile.kind == "lot" and bool(group)
                        and all(game.owners[j] == player.id for j in group))
            if complete_only and not complete:
                continue
            cushion = 0
            if player.cash - cost < reserve + cushion:
                continue
            # Сколько ренты вернёт выкуп.
            if tile.kind == "station":
                count = sum(game.owners[j] == player.id for j in STATIONS)
                restored = (25, 50, 100, 200)[min(count, 4) - 1] if count else 0
            elif tile.kind == "utility":
                count = sum(game.owners[j] == player.id for j in UTILITIES)
                restored = (10 if count == 2 else 4) * 7
            elif complete:
                restored = 2 * tile.base
            else:
                restored = tile.base
            score = restored * self._lot_traffic(tile) / max(1, cost)
            if complete:
                score *= 2.5
            if best_score is None or score > best_score:
                best_score, best = score, lot
        return best

    def _pick_mortgage(self, game, player, exclude_lot=None):
        options = game.bank_options().get("mortgage", {})
        best, best_score = None, None
        for lot, amount in options.items():
            if amount <= 0 or lot == exclude_lot:
                continue
            tile = BOARD[lot]
            group = GROUPS.get(tile.group, ())
            ours = sum(game.owners[j] == player.id for j in group) if group else 1
            # Одиночные участки закладываем охотнее, чем части монополий.
            penalty = 1.0
            if tile.kind == "lot" and ours >= 2:
                penalty = 3.0
            if tile.kind == "station" and sum(
                    game.owners[j] == player.id for j in STATIONS) >= 2:
                penalty = 2.0
            score = (game.rent(lot) * penalty + 1) / amount
            if best_score is None or score < best_score:
                best_score, best = score, lot
        return best

    # --- ответы на предложения -------------------------------------------

    def _reply(self, game, player, actions):
        deal = game.trade
        lot = deal["lot"]
        tile = BOARD[lot]
        price = deal["price"]
        nominal = tile.price or 1
        group = GROUPS.get(tile.group, ())
        mort = game.mortgaged[lot]
        equity = nominal - (tile.mortgage if mort else 0)
        interest = tile.interest if mort else 0

        def completes(owner_id):
            return bool(group) and all(game.owners[j] == owner_id
                                       for j in group if j != lot)

        if not deal.get("countered"):
            # Мы — продавец, соперник предлагает цену за наш участок.
            buyer = game.players[deal["from"]]
            limit = game.trade_limit(buyer, lot)
            buyer_wants = completes(buyer.id)
            if buyer_wants:
                # Никогда не отдаём участок, завершающий монополию соперника.
                return {"type": "reject"}
            we_monopoly = completes(player.id)
            own_other = any(game.owners[j] == player.id
                            for j in group if j != lot) if group else False
            if we_monopoly or own_other:
                minimum = int(nominal * 2.0)
            elif tile.kind in ("station", "utility"):
                minimum = int(nominal * 1.5)
            else:
                minimum = int(nominal * 1.5)
            if price >= minimum and price >= equity:
                return {"type": "accept"}
            # Человеку можно сделать встречное предложение, если торг уместен.
            if buyer.kind == "human" and "counter" in actions and not (
                    we_monopoly or own_other):
                target = min(limit, max(minimum, int(nominal * 1.5)))
                if target > price:
                    return {"type": "counter", "price": target}
            return {"type": "reject"}

        limit = game.trade_limit(player, lot)
        # Мы — покупатель, продавец ответил встречной ценой.
        we_complete = completes(player.id)
        block = self._blocks_opponent_monopoly(game, player, lot)
        if we_complete:
            maximum = int(nominal * self.MONOPOLY_REPLY_PREMIUM)
        elif block:
            maximum = int(nominal * 1.3)
        elif group and any(game.owners[j] == player.id for j in group if j != lot):
            maximum = int(nominal * 1.15)
        elif tile.kind in ("station", "utility"):
            maximum = int(nominal * 1.05)
        else:
            maximum = int(nominal * 1.05)
        max_price = min(maximum, limit)
        cushion = self._reserve(game, player)
        if price <= max_price and price + interest <= player.cash - cushion:
            return {"type": "accept"}
        return {"type": "reject"}

    # --- покупка и аукцион ------------------------------------------------

    def _buy_phase(self, game, player, actions):
        lot = player.pos
        tile = BOARD[lot]
        if "buy" in actions and player.cash - tile.price >= self.base_reserve:
            # Покупаем всё, что можем: даже невыгодный участок лучше
            # отдать за номинал, чем уступить сопернику, а при нужде его
            # всегда можно заложить.
            return {"type": "buy"}
        # Не хватает наличных (или мешает резерв) — идём на аукцион.
        if "auction" in actions:
            return {"type": "auction"}
        return {"type": actions[0]}

    def _auction(self, game, player):
        auction = game.auction
        lot = auction["lot"]
        max_bid = self._max_bid(game, player, lot)
        max_bid = min(max_bid, player.cash)
        # Можно перебить ставку любым целым на 1 $ выше: платим минимум,
        # а соперник к тому же округляет следующий шаг до +10.
        if auction["bid"] < max_bid:
            return {"type": "bid", "amount": auction["bid"] + 1}
        return {"type": "pass"}

    # --- долги, залог и перевод -------------------------------------------

    def _group_complete_by(self, game, owner, group):
        return bool(group) and all(game.owners[i] == owner for i in group)

    def _rent_at_level(self, game, lot, level):
        tile = BOARD[lot]
        owner = game.owners[lot]
        if owner < 0 or game.mortgaged[lot]:
            return 0
        if tile.kind == "station":
            count = sum(game.owners[i] == owner for i in STATIONS)
            return (25, 50, 100, 200)[count - 1] if count else 0
        if tile.kind == "utility":
            count = sum(game.owners[i] == owner for i in UTILITIES)
            return (10 if count == 2 else 4) * sum(game.dice or (7,))
        if tile.kind == "lot" and self._group_complete_by(
                game, owner, GROUPS.get(tile.group, ())):
            return tile.rents[level] if level else 2 * tile.base
        return tile.base

    def _debt(self, game, player, actions):
        options = game.bank_options()
        candidates = []
        for kind in ("mortgage", "sell_building", "sell_group"):
            for lot, amount in options.get(kind, {}).items():
                if amount <= 0:
                    continue
                if kind == "mortgage":
                    loss = game.rent(lot)
                    # Не разоряем собранную монополию, если есть выбор.
                    tile = BOARD[lot]
                    group = GROUPS.get(tile.group, ())
                    if (tile.kind == "lot" and group
                            and all(game.owners[j] == player.id for j in group)):
                        loss = loss * 2 + 1
                    penalty = 0.0
                elif kind == "sell_building":
                    level = game.levels[lot]
                    loss = max(0, self._rent_at_level(game, lot, level)
                               - self._rent_at_level(game, lot, level - 1))
                    # Продажа дома/отеля невозвратно теряет половину
                    # стоимости постройки, поэтому штрафуем сильнее залога.
                    penalty = 0.25
                else:
                    group = GROUPS.get(BOARD[lot].group, ())
                    loss = sum(max(0, self._rent_at_level(game, j, game.levels[j])
                                   - self._rent_at_level(game, j, 0))
                               for j in group)
                    penalty = 0.35
                score = loss / max(1, amount) + penalty
                candidates.append((score, kind, lot))
        if candidates:
            candidates.sort(key=lambda item: (item[0], item[1], item[2]))
            return {"type": candidates[0][1], "lot": candidates[0][2]}
        for kind in ("mortgage", "sell_building", "sell_group"):
            if options.get(kind):
                return {"type": kind, "lot": next(iter(options[kind]))}
        return {"type": actions[0]}

    def _transfer(self, game, player, actions):
        lot = game.trade["lot"]
        tile = BOARD[lot]
        cost = tile.mortgage + tile.interest
        if "redeem" not in actions:
            return {"type": "keep_mortgage"}
        reserve = self._reserve(game, player)
        group = GROUPS.get(tile.group, ())
        complete = (tile.kind == "lot" and bool(group)
                    and all(game.owners[j] == player.id for j in group))
        cushion = 0 if complete else 50
        if player.cash - cost >= reserve + cushion:
            return {"type": "redeem", "lot": lot}
        return {"type": "keep_mortgage"}

    # --- тюрьма -----------------------------------------------------------

    def _jail_decision(self, game, player, actions, reserve):
        properties = [i for i, t in enumerate(BOARD)
                      if t.kind in ("lot", "station", "utility")]
        unowned = sum(1 for i in properties if game.owners[i] < 0)
        occupied = sum(1 for i in properties
                       if game.owners[i] >= 0 and game.owners[i] != player.id)
        developed = sum(1 for i in properties
                        if game.owners[i] not in (-1, player.id)
                        and game.levels[i] > 0)
        max_rent = max((game.rent(i) for i in properties
                        if game.owners[i] not in (-1, player.id)), default=0)
        dangerous = developed >= 4 or max_rent >= 300
        busy = occupied / len(properties) >= 0.55 if properties else False
        low_cash = player.cash < max(50, reserve)
        if not self.USE_JAIL_EXIT:
            return {"type": "roll"}
        if dangerous or (busy and unowned < 6) or low_cash:
            # В тюрьме безопаснее: пропускаем опасные клетки и ждём дубль.
            return {"type": "roll"}
        if "release" in actions:
            return {"type": "release"}
        if "bail" in actions and player.cash >= 50 + reserve:
            return {"type": "bail"}
        return {"type": "roll"}
