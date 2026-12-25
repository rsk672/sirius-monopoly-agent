"""Снимок игры, ограничения действий и проверка решения модели."""

from engine import BOARD, GROUPS, ROUND_LIMIT, TRADE_LIMIT


def snapshot(game):
    """Только публичные данные. Для расчётов оставляем удобные массивы движка."""
    return dict(
        me=game.actor.id,
        active=game.active,
        round=game.round,
        limit=ROUND_LIMIT,
        phase=game.phase,
        doubles=game.doubles,
        stock=game.stock(),
        trades_left=TRADE_LIMIT - game.trade_count,
        players=[
            dict(id=p.id, pos=p.pos, cash=p.cash, capital=game.worth(p),
                 out=p.out, jail=p.jail)
            for p in game.players
        ],
        owners=list(game.owners),
        levels=list(game.levels),
        mortgaged=list(game.mortgaged),
        rent=[game.rent(i) for i in range(len(BOARD))],
        auction=(
            {**game.auction, "dropped": list(game.auction["dropped"])} if game.auction else None
        ),
        trade=dict(game.trade) if game.trade else None,
        debt=(
            {k: game.debts[0][k] for k in ("payer", "recipient", "amount")} if game.debts else None
        ),
    )


def completes_street(s, buyer, lot):
    """Только цветовые группы дают право строить дома."""
    tile = BOARD[lot]
    return tile.kind == "lot" and all(
        s["owners"][i] == buyer for i in GROUPS[tile.group] if i != lot
    )


def first_house_budget(s, lot, price):
    """Цена последнего участка, немедленный выкуп залогов улицы и один дом."""
    group = GROUPS[BOARD[lot].group]
    redemption = sum(BOARD[i].mortgage + BOARD[i].interest for i in group if s["mortgaged"][i])
    return price + redemption + BOARD[lot].build


FIELDS = {
    "offer": ("lot", "price"), "sell": ("lot", "buyer", "price"),
    "limit": ("amount",), "counter": ("price",),
    "build": ("lot",), "mortgage": ("lot",), "redeem": ("lot",),
    "sell_group": ("lot",), "sell_building": ("lot",),
}


def menu(game):
    """Допустимые команды и цены с учётом уже отправленных предложений."""
    p = game.actor
    out = {}
    for k in game.actions():
        if k == "bid":
            if game.auction["bid"] < p.cash:
                out["limit"] = {"amount": [game.auction["bid"] + 1, p.cash]}
        elif k in ("sell_group", "sell_building", "mortgage", "redeem"):
            out[k] = {"lot_to_bank_amount": game.bank_options()[k]}
        elif k == "build":
            out[k] = {"lots": game.developable(p)}
        elif k == "offer":
            prices = {}
            for i in game.sale_lots(p):
                key = (game.owners[i], i)
                low = game.sent_trades.get(key, 0) + 1
                high = game.trade_limit(p, i)
                if low <= high:
                    prices[i] = [low, high]
            if prices:
                out[k] = {"price_by_lot": prices}
        elif k == "sell":
            # Минимум 1. После отказа продать тому же покупателю можно лишь дешевле.
            caps = {}
            for i in game.own_sale_lots(p):
                for other in game.players:
                    if other == p or other.out:
                        continue
                    high = game.trade_limit(other, i)
                    previous = game.sent_trades.get((p.id, i, other.id))
                    if previous is not None:
                        high = min(high, previous - 1)
                    if high >= 1:
                        caps.setdefault(i, {})[other.id] = high
            if caps:
                out[k] = {"max_price_by_lot_then_buyer": caps}
        elif k == "counter":
            t = game.trade
            out[k] = {"price": [t["price"] + 1, game.trade_limit(game.players[t["from"]], t["lot"])]}
        else:
            out[k] = {}
    return out


def resolve(reply, options):
    """Из одного семантического ответа получаем команду движка или понятную ошибку."""
    kind = reply.get("action") if isinstance(reply, dict) else None
    if not isinstance(kind, str) or kind not in options:
        raise ValueError("Укажи доступный тип действия в поле action.")
    fields = FIELDS.get(kind, ())
    if set(reply) != {"action", *fields} or any(type(reply[k]) is not int for k in fields):
        raise ValueError(f"Для {kind} нужны ровно поля action и целые параметры {fields}.")
    limits = options[kind]
    lot = reply.get("lot")
    if kind == "offer":
        bounds = limits["price_by_lot"].get(lot)
        if not bounds:
            raise ValueError("Этот участок сейчас нельзя купить у другого игрока.")
        if not bounds[0] <= reply["price"] <= bounds[1]:
            previous = f"Уже предлагали {bounds[0] - 1}. " if bounds[0] > 1 else ""
            raise ValueError(
                f"Покупка №{lot}. {previous}Допустимый диапазон цен от {bounds[0]} до {bounds[1]} включительно. "
                "Можно выбрать другое доступное действие."
            )
    elif kind == "sell":
        high = limits["max_price_by_lot_then_buyer"].get(lot, {}).get(reply["buyer"], 0)
        if not high:
            raise ValueError("Участок недоступен для продажи этому покупателю.")
        if not 1 <= reply["price"] <= high:
            raise ValueError(
                f"Продажа №{lot} игроку {reply['buyer']}. Допустимый диапазон цен от 1 до {high} включительно. "
                "Можно выбрать другое доступное действие."
            )
    elif kind in ("counter", "limit"):
        field = fields[0]
        low, high = limits[field]
        if not low <= reply[field] <= high:
            raise ValueError(f"Поле {field} должно быть от {low} до {high}.")
    elif "lot" in fields:
        lots = limits["lots"] if kind == "build" else limits["lot_to_bank_amount"]
        if lot not in lots:
            raise ValueError("Выбери участок, доступный для этого действия.")
    return {"type": kind, **{k: reply[k] for k in fields}}


def forced_action(options):
    """Действие без выбора, включая единственный участок для залога или стройки."""
    if len(options) != 1:
        return None
    kind, limits = next(iter(options.items()))
    if not limits:
        return {"type": kind}
    if FIELDS[kind] == ("lot",):
        lots = limits["lots"] if kind == "build" else limits["lot_to_bank_amount"]
        if len(lots) == 1:
            return {"type": kind, "lot": next(iter(lots))}
    return None
