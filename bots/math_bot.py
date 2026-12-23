"""Математический бот: вероятности, ожидаемая рента и ценность решений.

Что умеет:
- Строит распределение следующего броска (2d6) с учётом тюрьмы, дублей и переходов по карточкам «Шанс»/«Казна».
- Считает ожидаемую ренту и налоги на следующем ходу и на их основе держит динамический резерв.
- Оценивает участки по вероятности попадания на них (трафик), монопольной ренте, потенциалу застройки и блокировке соперников.
- Покупка: покупает при достаточной ликвидности; стратегически важный лот может купить, немного затронув резерв.
- Аукцион: поднимает ставку минимальным шагом до расчётной ценности лота с учётом наличных и риска.
- Стройка: выбирает дом/отель с максимальным приростом ожидаемой ренты на вложенный доллар.
- Залоги и долги: выкупает залоги по доходности; при долге выбирает действие с минимальной потерей капитала и будущей ренты.
- Торговля: выкупает недостающие участки своих монополий и блокирует чужие; не отдаёт сопернику клетку, завершающую его монополию.
- Тюрьма: сравнивает ожидаемую выгоду выхода с расходами/риском на поле; выходит на свободной доске и сидит при опасной.
- Все действия проверяются по `game.actions()` и `game.bank_options()`, бот не выбирает недопустимых действий.
"""
from engine import (
    BOARD, CHANCE_CARDS, CHEST_CARDS, GROUPS, ROUND_LIMIT,
    STATIONS, UTILITIES,
)

_RESPONSE_CACHE = {}
_TRAFFIC_CACHE = {}
_DICE = [(a + b, a == b) for a in range(1, 7) for b in range(1, 7)]


def _jail_index():
    return next((i for i, tile in enumerate(BOARD) if tile.kind == "jail"), 10)


def _card_pool(deck, held):
    return [(card, card.get("weight", 1)) for card in deck
            if not (held and card.get("token"))]


def _landing_responses(held_chance, held_chest):
    """Вероятности конечной клетки после попадания на каждую клетку."""
    key = (len(BOARD), held_chance, held_chest)
    cached = _RESPONSE_CACHE.get(key)
    if cached is not None:
        return cached
    n = len(BOARD)
    jail = _jail_index()

    def resolve(pos, seen):
        if pos in seen:
            return {pos: 1.0}
        tile = BOARD[pos]
        if tile.kind not in ("chance", "chest"):
            return {pos: 1.0}
        if tile.kind == "chance":
            pool = _card_pool(CHANCE_CARDS, held_chance)
        else:
            pool = _card_pool(CHEST_CARDS, held_chest)
        total = sum(weight for _, weight in pool)
        out = {}
        for card, weight in pool:
            prob = weight / total
            if card.get("jail"):
                sub = {jail: 1.0}
            elif card.get("back"):
                sub = resolve((pos - 3) % n, seen | {pos})
            elif "move" in card:
                sub = resolve(card["move"] % n, seen | {pos})
            elif card.get("station"):
                target = next((i for i in STATIONS if i > pos), STATIONS[0])
                sub = resolve(target, seen | {pos})
            elif card.get("utility"):
                target = next((i for i in UTILITIES if i > pos), UTILITIES[0])
                sub = resolve(target, seen | {pos})
            else:
                sub = {pos: 1.0}
            for dest, p in sub.items():
                out[dest] = out.get(dest, 0.0) + prob * p
        return out

    responses = [resolve(i, set()) for i in range(n)]
    _RESPONSE_CACHE[key] = responses
    return responses


def _traffic_responses(held_chance, held_chest):
    """Как _landing_responses, но вынужденная отправка в тюрьму — ключ n."""
    key = ("traffic", len(BOARD), held_chance, held_chest)
    cached = _RESPONSE_CACHE.get(key)
    if cached is not None:
        return cached
    n = len(BOARD)

    def resolve(pos, seen):
        if pos in seen:
            return {pos: 1.0}
        tile = BOARD[pos]
        if tile.kind == "go_to_jail":
            return {n: 1.0}
        if tile.kind not in ("chance", "chest"):
            return {pos: 1.0}
        if tile.kind == "chance":
            pool = _card_pool(CHANCE_CARDS, held_chance)
        else:
            pool = _card_pool(CHEST_CARDS, held_chest)
        total = sum(weight for _, weight in pool)
        out = {}
        for card, weight in pool:
            prob = weight / total
            if card.get("jail"):
                sub = {n: 1.0}
            elif card.get("back"):
                sub = resolve((pos - 3) % n, seen | {pos})
            elif "move" in card:
                sub = resolve(card["move"] % n, seen | {pos})
            elif card.get("station"):
                target = next((i for i in STATIONS if i > pos), STATIONS[0])
                sub = resolve(target, seen | {pos})
            elif card.get("utility"):
                target = next((i for i in UTILITIES if i > pos), UTILITIES[0])
                sub = resolve(target, seen | {pos})
            else:
                sub = {pos: 1.0}
            for dest, p in sub.items():
                out[dest] = out.get(dest, 0.0) + prob * p
        return out

    responses = [resolve(i, set()) for i in range(n)]
    _RESPONSE_CACHE[key] = responses
    return responses


def _traffic():
    """Вероятность попадания на клетку за ход с учётом тюрьмы и карточек."""
    key = len(BOARD)
    cached = _TRAFFIC_CACHE.get(key)
    if cached is not None:
        return cached
    n = len(BOARD)
    jail = _jail_index()
    responses = _traffic_responses(False, False)
    # Состояния: 0..n-1 — свободный игрок на клетке; n..n+2 — в тюрьме
    # с 3, 2 и 1 оставшейся попыткой выбросить дубль.
    states = n + 3
    transitions = []
    landings = []
    for state in range(states):
        nxt = [0.0] * states
        land = [0.0] * n
        for move, is_double in _DICE:
            p = 1.0 / 36.0
            if state < n:
                for dest, q in responses[(state + move) % n].items():
                    if dest == n:
                        nxt[n + 2] += p * q
                    else:
                        nxt[dest] += p * q
                        land[dest] += p * q
                continue
            attempts = n + 2 - state + 1  # 3, 2, 1
            if is_double or attempts == 1:
                for dest, q in responses[(jail + move) % n].items():
                    if dest == n:
                        nxt[n + 2] += p * q
                    else:
                        nxt[dest] += p * q
                        land[dest] += p * q
            else:
                nxt[state + 1] += p
        transitions.append(nxt)
        landings.append(land)
    dist = [0.0] * states
    dist[0] = 1.0
    traffic = [0.0] * n
    for _ in range(120):
        nxt_state = [0.0] * states
        for state, value in enumerate(dist):
            if not value:
                continue
            for dest, p in enumerate(landings[state]):
                if p:
                    traffic[dest] += value * p
            for dest, p in enumerate(transitions[state]):
                if p:
                    nxt_state[dest] += value * p
        dist = nxt_state
    _TRAFFIC_CACHE[key] = [value / 120.0 for value in traffic]
    return _TRAFFIC_CACHE[key]


class MathBot:
    """Стратегия, принимающая решения по ожидаемой доходности и риску."""

    # Предельные наценки на аукционе/в сделке сверх номинала.
    COMPLETE_CAP = 1.85
    BLOCK_CAP = 1.50
    SYNERGY_CAP = 1.55
    STATION_CAP = (1.00, 1.25, 1.45, 1.55)

    def __init__(self, reserve=None):
        # reserve оставлен в сигнатуре для совместимости с общим bot_params.
        # Фактический резерв пересчитывается по вероятностям каждый ход.
        pass

    # --- вероятностная модель ------------------------------------------------

    def _roll_distribution(self, game, player=None, *, pos=None, jail=None,
                           doubles=None, held_chance=None, held_chest=None):
        """Распределение клетки, на которой игрок окажется после броска."""
        n = len(BOARD)
        if player is not None:
            pos = player.pos if pos is None else pos
            jail = player.jail if jail is None else jail
            if held_chance is None:
                held_chance = any("Шанс" in p.tokens for p in game.players)
            if held_chest is None:
                held_chest = any("Общественная казна" in p.tokens for p in game.players)
        if jail is None:
            jail = 0
        if doubles is None:
            doubles = game.doubles if player is not None and game.actor is player else 0
        responses = _landing_responses(bool(held_chance), bool(held_chest))
        jail_pos = _jail_index()
        out = [0.0] * n
        for move, is_double in _DICE:
            p = 1.0 / 36.0
            if jail > 0:
                if is_double:
                    dest = responses[(pos + move) % n]
                    for i, q in dest.items():
                        out[i] += p * q
                elif jail > 1:
                    out[pos] += p
                else:
                    dest = responses[(pos + move) % n]
                    for i, q in dest.items():
                        out[i] += p * q
            elif is_double and doubles >= 2:
                out[jail_pos] += p
            else:
                dest = responses[(pos + move) % n]
                for i, q in dest.items():
                    out[i] += p * q
        return out

    def _rent_for_level(self, tile, level, complete):
        if tile.kind != "lot":
            return 0
        if complete:
            return tile.rents[level] if level else 2 * tile.base
        return tile.base

    def _rent_if(self, game, lot, owner_id, assume_owns=False, level=None):
        """Рента с клетки, если она принадлежит owner_id (без учёта залога)."""
        tile = BOARD[lot]
        if level is None:
            level = game.levels[lot]
        if tile.kind == "lot":
            group = GROUPS.get(tile.group, ())
            complete = bool(group) and all(
                game.owners[j] == owner_id or (assume_owns and j == lot)
                for j in group
            )
            return self._rent_for_level(tile, level, complete)
        if tile.kind == "station":
            count = sum(game.owners[j] == owner_id for j in STATIONS)
            if assume_owns and lot in STATIONS and game.owners[lot] != owner_id:
                count += 1
            return (25, 50, 100, 200)[min(max(count, 1), 4) - 1] if count else 0
        if tile.kind == "utility":
            count = sum(game.owners[j] == owner_id for j in UTILITIES)
            if assume_owns and lot in UTILITIES and game.owners[lot] != owner_id:
                count += 1
            return (10 if count >= 2 else 4) * 7
        return 0

    def _card_stay_cost(self, game, player, kind):
        """Ожидаемые траты по карточке, которая не двигает игрока."""
        if kind == "chance":
            deck = CHANCE_CARDS
        elif kind == "chest":
            deck = CHEST_CARDS
        else:
            return 0.0
        held = any(
            ("Шанс" if kind == "chance" else "Общественная казна") in p.tokens
            for p in game.players)
        pool = []
        for card, weight in _card_pool(deck, held):
            if any(key in card for key in ("move", "back", "station", "utility", "jail")):
                continue
            pool.append((card, weight))
        total = sum(weight for _, weight in pool)
        if not total:
            return 0.0
        others = sum(1 for p in game.players if p.id != player.id and not p.out)
        result = 0.0
        houses, hotels = game.buildings(player.id)
        for card, weight in pool:
            if "gain" in card:
                cost = -card["gain"]
            elif "each" in card:
                cost = -card["each"] * others
            elif "repair" in card:
                cost = houses * card["repair"][0] + hotels * card["repair"][1]
            else:
                cost = 0
            result += weight * cost
        return result / total

    def _landing_cost(self, game, player, index):
        """Сколько игрок в среднем заплатит, попав на клетку."""
        tile = BOARD[index]
        if tile.kind in ("lot", "station", "utility"):
            owner = game.owners[index]
            if owner < 0 or owner == player.id or game.mortgaged[index]:
                return 0.0
            return float(self._rent_if(game, index, owner))
        if tile.kind == "tax":
            return float(tile.price)
        if tile.kind in ("chance", "chest"):
            return self._card_stay_cost(game, player, tile.kind)
        return 0.0

    def _roll_info(self, game, player, pos=None, jail=None, doubles=None):
        """Распределение, ожидаемые траты и резерв на следующий бросок."""
        dist = self._roll_distribution(
            game, player, pos=pos, jail=jail, doubles=doubles)
        expense = 0.0
        max_cost = 0.0
        for i, p in enumerate(dist):
            if p <= 0:
                continue
            cost = self._landing_cost(game, player, i)
            expense += p * cost
            if cost > max_cost:
                max_cost = cost
        expense = max(0.0, expense)
        reserve = int(expense * 1.2 + min(120.0, max_cost * 0.18) + 25)
        return dist, expense, reserve

    # --- оценка собственности и сделок --------------------------------------

    def _live_opponents(self, game, player):
        return max(1, sum(1 for p in game.players if p.id != player.id and not p.out))

    def _build_need(self, game, player):
        """Минимальная стоимость дома в уже готовой к застройке монополии."""
        candidates = game.developable(player)
        if not candidates:
            return 0
        return min(BOARD[i].build for i in candidates)

    def _would_complete(self, game, owner_id, lot):
        tile = BOARD[lot]
        if tile.kind != "lot":
            return False
        group = GROUPS.get(tile.group, ())
        return bool(group) and all(
            game.owners[j] == owner_id for j in group if j != lot)

    def _blocks_opponent(self, game, player, lot):
        tile = BOARD[lot]
        if tile.kind != "lot":
            return False
        group = GROUPS.get(tile.group, ())
        if not group:
            return False
        return any(
            p.id != player.id and not p.out
            and all(game.owners[j] == p.id for j in group if j != lot)
            for p in game.players
        )

    def _own_in_group(self, game, player, lot):
        tile = BOARD[lot]
        if tile.kind != "lot":
            return 0
        group = GROUPS.get(tile.group, ())
        return sum(game.owners[j] == player.id for j in group if j != lot)

    def _max_buy_price(self, game, player, lot):
        """Максимальная разумная цена приобретения лота (с учётом долга)."""
        tile = BOARD[lot]
        nominal = max(1, tile.price)
        cap = float(nominal)
        if tile.kind == "lot":
            if self._would_complete(game, player.id, lot):
                cap = nominal * self.COMPLETE_CAP
            elif self._blocks_opponent(game, player, lot):
                cap = nominal * self.BLOCK_CAP
            elif self._own_in_group(game, player, lot) > 0:
                cap = nominal * self.SYNERGY_CAP
        elif tile.kind == "station":
            owned = sum(game.owners[j] == player.id for j in STATIONS)
            cap = nominal * self.STATION_CAP[min(owned, 3)]
        elif tile.kind == "utility":
            owned = sum(game.owners[j] == player.id for j in UTILITIES)
            if owned:
                cap = nominal * (1.20 if owned >= 2 else 1.12)
        if game.mortgaged[lot]:
            cap -= tile.mortgage + tile.interest
        # Немного учитываем реальный трафик: редкие дорогие одиночки дешевле.
        traffic = _traffic()[lot]
        if tile.kind == "lot" and not self._would_complete(game, player.id, lot) \
                and not self._blocks_opponent(game, player, lot):
            fair = traffic * 1500 * max(1, tile.base)
            cap = min(cap, max(float(nominal), fair * 0.75))
        return max(1, int(cap))

    def _max_offer(self, game, player, lot, reserve, completes=False):
        """Цена, которую мы готовы предложить за чужой участок."""
        price = self._max_buy_price(game, player, lot)
        limit = game.trade_limit(player, lot)
        build_need = 0 if completes else self._build_need(game, player)
        if completes:
            floor = max(5, reserve // 2)
        elif self._blocks_opponent(game, player, lot):
            floor = max(5, reserve // 2) + build_need
        else:
            floor = reserve + 20 + build_need
        affordable = player.cash - floor
        return max(0, min(price, affordable, limit))

    def _offer_candidates(self, game, player):
        result = []
        for lot in game.sale_lots(player):
            tile = BOARD[lot]
            if game.mortgaged[lot] and not self._would_complete(game, player.id, lot):
                continue
            owner_id = game.owners[lot]
            owner = game.players[owner_id]
            if owner.out:
                continue
            completes = self._would_complete(game, player.id, lot)
            blocks = self._blocks_opponent(game, player, lot)
            own = self._own_in_group(game, player, lot)
            priority = 0
            if completes:
                priority = 100
            elif blocks:
                priority = 92
            elif tile.kind == "lot" and own > 0:
                priority = 62 + own * 8
            elif tile.kind == "station":
                owned = sum(game.owners[j] == player.id for j in STATIONS)
                if owned:
                    priority = 48 + owned * 8
            elif tile.kind == "utility":
                owned = sum(game.owners[j] == player.id for j in UTILITIES)
                if owned:
                    priority = 42 + owned * 8
            if not priority:
                continue
            # Не тратим сделки на заложенные участки без явной монополии.
            if game.mortgaged[lot] and not completes:
                continue
            max_price = self._max_offer(game, player, lot, 0, completes)
            if max_price <= 0:
                continue
            priority += int(_traffic()[lot] * 100)
            result.append((priority, -tile.price, lot, completes, max_price))
        result.sort(reverse=True)
        return result

    # --- выбор действия ------------------------------------------------------

    def choose_action(self, game):
        player = game.actor
        actions = game.actions()
        if not actions:
            return {"type": "roll"}
        phase = game.phase
        if phase == "debt":
            return self._debt(game, player, actions)
        if phase == "transfer":
            return self._transfer(game, player, actions)
        if phase == "buy":
            return self._buy(game, player, actions)
        if phase == "auction":
            return self._auction(game, player)
        if phase == "reply":
            return self._reply(game, player, actions)
        return self._roll_phase(game, player, actions)

    def _buy(self, game, player, actions):
        if "buy" not in actions:
            if "auction" in actions:
                return {"type": "auction"}
            return {"type": actions[0]}
        lot = player.pos
        tile = BOARD[lot]
        _, expense, reserve = self._roll_info(game, player)
        strategic = (self._would_complete(game, player.id, lot)
                     or self._blocks_opponent(game, player, lot)
                     or self._own_in_group(game, player, lot) > 0)
        build_need = 0 if self._would_complete(game, player.id, lot) else self._build_need(game, player)
        floor = (max(0, reserve // 2) if strategic else reserve) + build_need
        if player.cash - tile.price >= floor:
            return {"type": "buy"}
        # Если денег на покупку не хватает, но аукцион доступен — идём туда.
        if "auction" in actions:
            return {"type": "auction"}
        return {"type": actions[0]}

    def _auction(self, game, player):
        auction = game.auction
        lot = auction["lot"]
        tile = BOARD[lot]
        bid = auction["bid"]
        next_bid = bid + 1
        _, _, reserve = self._roll_info(game, player)
        completes = self._would_complete(game, player.id, lot)
        blocks = self._blocks_opponent(game, player, lot)
        strategic = completes or blocks
        build_need = 0 if completes else self._build_need(game, player)
        floor = (max(0, reserve // 2) if strategic else reserve) + build_need
        max_price = self._max_buy_price(game, player, lot)
        affordable = min(player.cash, player.cash - floor)
        max_bid = min(max_price, affordable)
        if next_bid <= max_bid and next_bid <= player.cash:
            return {"type": "bid", "amount": next_bid}
        return {"type": "pass"}

    def _transfer(self, game, player, actions):
        lot = game.trade["lot"]
        tile = BOARD[lot]
        cost = tile.mortgage + tile.interest
        if "redeem" not in actions:
            return {"type": "keep_mortgage"} if "keep_mortgage" in actions else {"type": actions[0]}
        _, _, reserve = self._roll_info(game, player)
        complete = self._would_complete(game, player.id, lot) or (
            tile.kind == "lot" and GROUPS.get(tile.group)
            and all(game.owners[j] == player.id for j in GROUPS[tile.group]))
        cushion = max(15, reserve // 3) if complete else max(35, reserve)
        if player.cash - cost >= cushion:
            return {"type": "redeem", "lot": lot}
        return {"type": "keep_mortgage"} if "keep_mortgage" in actions else {"type": actions[0]}

    def _debt(self, game, player, actions):
        options = game.bank_options()
        shortfall = max(0, game.debts[0]["amount"] - player.cash) if game.debts else 0
        traffic = _traffic()
        live = self._live_opponents(game, player)
        horizon = max(1.0, min(12.0, ROUND_LIMIT - game.round))
        candidates = []
        for kind in ("mortgage", "sell_building", "sell_group"):
            for lot, amount in options.get(kind, {}).items():
                if amount <= 0:
                    continue
                tile = BOARD[lot]
                if kind == "mortgage":
                    rent = self._rent_if(game, lot, player.id)
                    loss = tile.interest + traffic[lot] * rent * live * horizon * 0.5
                    group = GROUPS.get(tile.group, ())
                    if tile.kind == "lot" and group and all(
                            game.owners[j] == player.id for j in group):
                        loss += tile.price * 0.12
                elif kind == "sell_building":
                    level = game.levels[lot]
                    rent_now = self._rent_for_level(tile, level, True)
                    rent_prev = self._rent_for_level(tile, level - 1, True)
                    lost_rent = max(0, rent_now - rent_prev)
                    capital_loss = tile.build - amount
                    loss = capital_loss + traffic[lot] * lost_rent * live * horizon * 0.6
                else:
                    group = GROUPS.get(tile.group, ())
                    removed = sum(game.levels[j] * BOARD[j].build for j in group)
                    capital_loss = max(0, removed - amount)
                    lost_rent = 0.0
                    for j in group:
                        lvl = game.levels[j]
                        a = self._rent_for_level(BOARD[j], lvl, True)
                        b = self._rent_for_level(BOARD[j], 0, True)
                        lost_rent += max(0, a - b) * traffic[j]
                    loss = capital_loss + lost_rent * live * horizon * 0.7
                candidates.append((loss, amount, kind, lot))
        if candidates:
            covering = [c for c in candidates if c[1] >= shortfall]
            if covering:
                chosen = min(covering, key=lambda c: (c[0], c[1], c[2], c[3]))
            else:
                chosen = min(candidates, key=lambda c: (c[0] / c[1], c[0], c[1]))
            return {"type": chosen[2], "lot": chosen[3]}
        for kind in ("redeem", "mortgage", "sell_building", "sell_group"):
            opts = options.get(kind, {})
            if opts:
                return {"type": kind, "lot": next(iter(opts))}
        if "roll" in actions:
            return {"type": "roll"}
        return {"type": actions[0]} if actions else {"type": "roll"}

    def _reply(self, game, player, actions):
        deal = game.trade
        lot = deal["lot"]
        tile = BOARD[lot]
        price = deal["price"]
        _, _, reserve = self._roll_info(game, player)

        if not deal.get("countered"):
            # Мы — продавец: нам предлагают цену за наш участок.
            buyer = game.players[deal["from"]]
            if self._would_complete(game, buyer.id, lot):
                return {"type": "reject"}
            nominal = max(1, tile.price)
            debt = tile.mortgage + tile.interest if game.mortgaged[lot] else 0
            asset = max(1, nominal - debt)
            traffic = _traffic()[lot]
            live = self._live_opponents(game, player)
            horizon = max(1.0, min(12.0, ROUND_LIMIT - game.round))
            our_rent = 0.0 if game.mortgaged[lot] else self._rent_if(
                game, lot, player.id, assume_owns=True)
            future = traffic * our_rent * live * horizon * 0.5
            own = self._own_in_group(game, player, lot)
            buyer_own = self._own_in_group(game, buyer, lot)
            minimum = asset + future
            if own > 0:
                minimum = max(minimum, nominal * 1.8, asset * 1.8)
            elif buyer_own > 0:
                minimum = max(minimum, nominal * 1.5)
            elif tile.kind == "station":
                owned = sum(game.owners[j] == player.id for j in STATIONS)
                if owned >= 2:
                    minimum = max(minimum, nominal * 1.5)
            elif tile.kind == "utility":
                owned = sum(game.owners[j] == player.id for j in UTILITIES)
                if owned >= 2:
                    minimum = max(minimum, nominal * 1.4)
            else:
                minimum = max(minimum, nominal * 1.15)
            minimum = int(minimum + 0.999)
            if price >= minimum:
                return {"type": "accept"}
            if "counter" in actions:
                limit = game.trade_limit(buyer, lot)
                if limit > price and limit >= minimum:
                    return {"type": "counter", "price": max(price + 1, minimum)}
            return {"type": "reject"}

        # Мы — покупатель: получили встречную цену или предложение продавца.
        completes = self._would_complete(game, player.id, lot)
        blocks = self._blocks_opponent(game, player, lot)
        build_need = 0 if completes else self._build_need(game, player)
        floor = (max(0, reserve // 2) if (completes or blocks) else reserve) + build_need
        max_price = self._max_buy_price(game, player, lot)
        limit = game.trade_limit(player, lot)
        cap = min(max_price, player.cash - floor, limit)
        if price <= cap:
            return {"type": "accept"}
        return {"type": "reject"}

    # --- фаза броска: тюрьма, сделки, залоги, стройка -----------------------

    def _roll_phase(self, game, player, actions):
        _, expense, reserve = self._roll_info(game, player)

        if player.jail > 0:
            jail_action = self._jail_action(game, player, actions, reserve)
            if jail_action is not None:
                return jail_action

        if "offer" in actions:
            offer = self._offer(game, player, actions, reserve)
            if offer is not None:
                return offer

        # Сначала освобождаем залоги, без которых нельзя строить в своей
        # монополии, затем строим, затем выкупаем остальные залоги.
        if "redeem" in actions:
            lot = self._pick_redeem(game, player, actions, reserve, complete_only=True)
            if lot is not None:
                return {"type": "redeem", "lot": lot}

        if "build" in actions:
            build_floor = max(25, min(reserve, int(expense * 0.9) + 30))
            lot = self._pick_build(game, player, build_floor)
            if lot is not None:
                return {"type": "build", "lot": lot}

        if "redeem" in actions:
            lot = self._pick_redeem(game, player, actions, reserve, complete_only=False)
            if lot is not None:
                return {"type": "redeem", "lot": lot}

        if "roll" in actions:
            return {"type": "roll"}
        if "end_turn" in actions:
            return {"type": "end_turn"}
        return {"type": actions[0]}

    def _jail_action(self, game, player, actions, reserve):
        # Если осталась одна попытка, обычный бросок сам выведет из тюрьмы
        # (дубль бесплатно, иначе 50 $), поэтому платить bail смысла нет.
        if player.jail < 2:
            return None
        dist, expense, _ = self._roll_info(
            game, player, pos=player.pos, jail=0, doubles=0)
        opportunity = 0.0
        for i, p in enumerate(dist):
            if p <= 0:
                continue
            tile = BOARD[i]
            if tile.kind in ("lot", "station", "utility") and game.owners[i] < 0:
                value = 55.0 + tile.price * 0.1
                if self._own_in_group(game, player, i) > 0:
                    value += 25.0
                if self._blocks_opponent(game, player, i):
                    value += 25.0
                opportunity += p * value
        move_value = opportunity - expense
        if move_value <= 10.0:
            return None
        if "release" in actions:
            return {"type": "release"}
        if ("bail" in actions and move_value > 55.0
                and player.cash >= 50 + max(25, reserve // 2)):
            return {"type": "bail"}
        return None

    def _offer(self, game, player, actions, reserve):
        for priority, _, lot, completes, _ in self._offer_candidates(game, player):
            tile = BOARD[lot]
            nominal = max(1, tile.price)
            owner_id = game.owners[lot]
            max_price = self._max_offer(game, player, lot, reserve, completes)
            if max_price < nominal:
                continue
            limit = game.trade_limit(player, lot)
            max_price = min(max_price, limit)
            if max_price < nominal:
                continue
            previous = game.sent_trades.get((owner_id, lot))
            if previous is None:
                price = nominal
            else:
                if completes or priority >= 55:
                    target = max(previous + 1, int(nominal * 1.5))
                else:
                    target = previous + max(1, nominal // 10)
                price = min(max_price, target)
                if price <= previous:
                    continue
            price = min(int(price), max_price, limit)
            if price < nominal or price <= 0:
                continue
            if game.trade_blocked(owner_id, lot, price):
                continue
            return {"type": "offer", "lot": lot, "price": price}
        return None

    def _pick_redeem(self, game, player, actions, reserve, complete_only):
        if "redeem" not in actions:
            return None
        options = game.bank_options().get("redeem", {})
        if not options:
            return None
        traffic = _traffic()
        best_lot = None
        best_score = -1.0
        for lot, cost in options.items():
            tile = BOARD[lot]
            group = GROUPS.get(tile.group, ())
            complete = (tile.kind == "lot" and bool(group)
                        and all(game.owners[j] == player.id for j in group))
            if complete_only and not complete:
                continue
            floor = max(10, reserve // 2) if complete else reserve + 15
            if player.cash - cost < floor:
                continue
            rent = self._rent_if(game, lot, player.id, assume_owns=True)
            score = traffic[lot] * max(1, rent) / max(1, cost)
            if complete:
                score *= 2.5
            if score > best_score:
                best_score, best_lot = score, lot
        return best_lot

    def _pick_build(self, game, player, build_floor):
        candidates = game.developable(player)
        if not candidates:
            return None
        traffic = _traffic()
        live = self._live_opponents(game, player)
        stock = game.stock()
        best_lot = None
        best_score = -1.0
        for lot in candidates:
            tile = BOARD[lot]
            if player.cash - tile.build < build_floor:
                continue
            level = game.levels[lot]
            gain = (self._rent_for_level(tile, level + 1, True)
                    - self._rent_for_level(tile, level, True))
            if gain <= 0:
                continue
            score = gain * traffic[lot] * live / max(1, tile.build)
            next_level = level + 1
            if next_level == 5:
                # Отель возвращает дома в банк и снимает дефицит для своих.
                score *= 1.10
            elif next_level == 3 and stock["houses"] <= 8:
                score *= 1.08
            if score > best_score:
                best_score, best_lot = score, lot
        return best_lot



