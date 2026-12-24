"""Снимок игры, ограничения действий и проверка решения модели."""

from engine import BOARD, GROUPS, ROUND_LIMIT, TRADE_LIMIT
from bots.llm.strategy import TARGET_BY_LOT


def snapshot(game):
    """Только публичные данные. Для расчётов оставляем удобные массивы движка."""
    sales = {}
    for key, price in game.sent_trades.items():
        if len(key) == 3 and key[0] == game.actor.id:
            sales.setdefault(key[1], {})[key[2]] = price
    return dict(
        prior_sale_prices=sales,
        me=game.actor.id,
        active=game.active,
        round=game.round,
        limit=ROUND_LIMIT,
        phase=game.phase,
        dice=list(game.dice or ()),
        doubles=game.doubles,
        stock=game.stock(),
        build_sites=game.build_sites(game.actor),
        trades_left=TRADE_LIMIT - game.trade_count,
        players=[
            dict(id=p.id, pos=p.pos, cash=p.cash, capital=game.worth(p),
                 out=p.out, jail=p.jail, release_cards=len(p.tokens))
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


def race_view(s):
    """Положение в партии и улицы, до которых каждому из игроков остался один участок."""
    me = s["me"]
    rivals = [p for p in s["players"] if p["id"] != me and not p["out"]]
    my_capital = s["players"][me]["capital"]
    race = dict(
        lead=my_capital - max((p["capital"] for p in rivals), default=my_capital),
        rounds_after=s["limit"] - s["round"],
    )
    mine, theirs = [], {}
    for lots in GROUPS.values():
        for player in s["players"]:
            if player["out"]:
                continue
            who = player["id"]
            missing = [i for i in lots if s["owners"][i] != who]
            if len(missing) != 1:
                continue
            lot = missing[0]
            if who == me:
                mine.append(dict(lot=lot, owner=s["owners"][lot], nominal=BOARD[lot].price,
                                 with_house=first_house_budget(s, lot, BOARD[lot].price)))
            else:
                theirs.setdefault(who, []).append(lot)
    if mine:
        race["i_need"] = mine
    if theirs:
        race["rivals_need"] = theirs
    return race


def public_view(s):
    """Названия колонок отправляем один раз. Номера клеток совпадают с движком."""
    # limit(amount) — команда аукциона. Не называем так же число раундов.
    view = {
        ("final_round" if k == "limit" else k): v
        for k, v in s.items()
        if not k.startswith("_") and v is not None
        and k not in ("owners", "levels", "mortgaged", "rent", "prior_sale_prices", "dice", "build_sites")
    }
    view["race"] = race_view(s)
    view["columns"] = ["lot", "kind", "group", "owner", "price", "rent", "level",
                       "mortgaged", "build_cost", "rents_0_to_5", "mortgage", "interest"]
    view["board"] = []
    view["special"] = {}
    for i, t in enumerate(BOARD):
        if t.kind in ("lot", "station", "utility"):
            view["board"].append([i, t.kind, TARGET_BY_LOT[i], s["owners"][i], t.price, s["rent"][i],
                                  s["levels"][i], int(s["mortgaged"][i]), t.build,
                                  t.rents, t.mortgage, t.interest])
        else:
            view["special"][i] = [t.kind, t.price]
    if s["phase"] == "buy":
        view["lot"] = s["players"][s["me"]]["pos"]
    if s["auction"]:
        lot = s["auction"]["lot"]
        view["auction"] = dict(s["auction"], nominal=BOARD[lot].price,
                               completes_my_street=completes_street(s, s["me"], lot))
    if s["trade"]:
        deal = s["trade"]
        i = deal["lot"]
        view["trade"] = dict(lot=i, price=deal["price"], nominal=BOARD[i].price,
                             buyer=deal["from"], seller=deal["to"],
                             my_role="buyer" if s["me"] == deal["from"] else "seller")
        if deal["to"] == s["me"]:
            view["trade"]["buyer_completes_street"] = completes_street(s, deal["from"], i)
    return view


# Поля, которые модель должна заполнить для каждого типа действия.
FIELDS = {
    "offer": ("lot", "price"), "sell": ("lot", "buyer", "price"),
    "limit": ("amount",), "counter": ("price",),
    "build": ("lot",), "mortgage": ("lot",), "redeem": ("lot",),
    "sell_group": ("lot",), "sell_building": ("lot",),
}


def menu(game):
    """Все допустимые варианты по правилам движка. История не меняет цены и доступность."""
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


def two_lot_options(state, options):
    """Доступные пары. Обе покупки до броска, без залогов. Цены продавцов неизвестны."""
    pairs = []
    prices = options.get("offer", {}).get("price_by_lot", {})
    if not prices or state["trades_left"] < 2 or not state["stock"]["houses"]:
        return pairs
    me = state["me"]
    for lots in GROUPS.values():
        missing = [i for i in lots if state["owners"][i] != me]
        if len(lots) != 3 or len(missing) != 2 or any(state["mortgaged"][i] for i in lots):
            continue
        if all(i in prices for i in missing):
            cost = sum(BOARD[i].price for i in missing) + BOARD[missing[0]].build
            pairs.append(dict(lots=missing, sellers=[state["owners"][i] for i in missing],
                              with_house_at_nominal=cost))
    return pairs


def public_actions(options, state):
    """Показываем номиналы. Общий предел цены — деньги покупателя, особые ограничения отдельно."""
    actions = dict(options)
    if "offer" in options:
        prices = options["offer"]["price_by_lot"]
        buying = {"nominal_by_lot": {i: BOARD[i].price for i in prices}}
        # После отказа не подсказываем весь бюджет как цену повторной покупки.
        cash = state["players"][state["me"]]["cash"]
        previous = {i: low - 1 for i, (low, _) in prices.items() if low > 1}
        caps = {i: high for i, (_, high) in prices.items() if high < cash}
        if previous:
            buying["previous_offer_by_lot"] = previous
        if caps:
            buying["max_price_by_lot"] = caps
        targets = [i for i in prices if completes_street(state, state["me"], i)]
        if targets:
            buying["completes_my_street"] = targets
        pairs = two_lot_options(state, options)
        if pairs:
            buying["pairs"] = pairs
        actions["offer"] = buying
    if "sell" in options:
        lots = options["sell"]["max_price_by_lot_then_buyer"]
        buyers = sorted({buyer for limits in lots.values() for buyer in limits})
        selling = {"nominal_by_lot": {i: BOARD[i].price for i in lots}, "buyers": buyers}
        last = {i: b for i, limits in lots.items() for b in limits if completes_street(state, b, i)}
        if last:
            selling["completes_street_for_buyer_by_lot"] = last
        # 0 означает, что этому покупателю данный участок сейчас продать нельзя.
        special = [[i, b, limits.get(b, 0)] for i, limits in lots.items() for b in buyers
                   if limits.get(b, 0) != state["players"][b]["cash"]]
        if special:
            selling["exceptions_lot_buyer_max"] = special
        actions["sell"] = selling
    return actions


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
