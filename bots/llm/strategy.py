"""Публичные сводки и варианты действий, допустимые в текущем состоянии движка."""

from bots.llm.tools import rent_risk, liquidity_forecast, acquisition_outlook
from engine import BOARD, GROUPS, ROUND_LIMIT, STATIONS, UTILITIES


def purchase_summary(view: dict, use_tools: bool = False) -> dict:
    """Короткая сводка покупки. Для analyze_opponent нужны номера соперников."""
    lot = view["lot"]
    me = view["me"]
    if lot["kind"] == "lot":
        group = [s for s in view["owned_streets"] if s["group"] == lot["group"]]
    else:
        group = [s for s in view["other_properties"] if s["kind"] == lot["kind"]]

    players = [p for p in view["players"] if not p["out"]]
    cash = next(p["cash"] for p in players if p["id"] == me)
    rivals = {p["id"]: p["cash"] for p in players if p["id"] != me}
    summary = {
        "round": view["round"],
        "kind": lot["kind"],
        "price": lot["price"],
        "cash_after": cash - lot["price"],
        "mine_in_set": sum(s["owner"] == me for s in group),
        "rival_max_in_set": max((sum(s["owner"] == p["id"] for s in group)
                                 for p in players if p["id"] != me), default=0),
        "rival_cash": rivals if use_tools else list(rivals.values()),
    }
    if "reserve" in view:
        summary["reserve"] = view["reserve"]
        summary["cash_margin"] = summary["cash_after"] - view["reserve"]
    if lot["kind"] == "lot" and lot["group_lots"]:
        size = len(lot["group_lots"])
        summary.update(set_size=size, rent=lot["base_rent"], house=lot["build_cost"],
                       completes_district=summary["mine_in_set"] == size - 1,
                       blocks_district=summary["rival_max_in_set"] == size - 1)
    # Дешёвый расчёт выполняем всегда; отдельный вызов инструмента не нужен.
    summary["bad_rolls"] = rent_risk(view)["bad_rolls"]
    if view.get("extended_tools"):
        summary["liquidity"] = liquidity_forecast(view)
        summary["acquisition"] = acquisition_outlook(view)
    return summary


def _set(lot):
    tile = BOARD[lot]
    if tile.kind == "lot":
        return GROUPS[tile.group]
    return STATIONS if tile.kind == "station" else UTILITIES


def _property(game, lot):
    tile = BOARD[lot]
    data = {"kind": tile.kind, "value": tile.price, "set_owners": [game.owners[i] for i in _set(lot)]}
    if game.mortgaged[lot]:
        data.update(mortgage=tile.mortgage, interest=tile.interest)
    return data


def _assets(game, player):
    lots = [i for i, owner in enumerate(game.owners) if owner == player.id]
    return {
        "id": player.id, "cash": player.cash, "worth": game.worth(player),
        "lots": len(lots), "mortgaged": sum(game.mortgaged[i] for i in lots),
        "districts": sum(all(game.owners[i] == player.id for i in group) for group in GROUPS.values()),
        "max_rent": max((game.rent(i) for i in lots), default=0),
    }


def review_summary(game, reserve, starting_cash):
    return {
        "seat": game.actor.id, "round": game.round, "round_limit": ROUND_LIMIT,
        "starting_cash": starting_cash, "current_reserve": reserve,
        "players": [_assets(game, p) for p in game.players if not p.out],
    }


def strategy_view(game, reserve):
    player = game.actor
    view = {
        "round": game.round, "phase": game.phase, "me": player.id, "cash": player.cash,
        "reserve": reserve, "position": player.pos, "jail": player.jail,
        "round_limit": ROUND_LIMIT,
        "my_assets": _assets(game, player),
        "rivals": [_assets(game, p) for p in game.players if not p.out and p != player],
        "rival_cash": {p.id: p.cash for p in game.players if not p.out and p != player},
    }
    if game.phase == "auction":
        auction = game.auction
        lot = auction["lot"]
        view.update(lot=lot, bid=auction["bid"], leader=auction["leader"], **_property(game, lot))
    elif game.phase in ("reply", "transfer"):
        deal = game.trade
        lot = deal["lot"]
        view["trade"] = {"buyer": deal["from"], "seller": deal["to"], "price": deal["price"],
                         "lot": lot, **_property(game, lot)}
    elif game.phase == "debt":
        view["shortfall"] = game.debts[0]["amount"] - player.cash
    return view


def response_options(game):
    if game.phase == "reply":
        deal = game.trade
        options = [{"type": "accept"}, {"type": "reject"}]
        if "counter" in game.actions():
            limit = game.trade_limit(game.players[deal["from"]], deal["lot"])
            options.append({"type": "counter", "price_range": [deal["price"] + 1, limit]})
        return options

    bank = game.bank_options()
    if game.phase == "transfer":
        lot = game.trade["lot"]
        options = [{"type": "keep_mortgage", "cost": BOARD[lot].interest}]
        if lot in bank["redeem"]:
            options.append({"type": "redeem", "lot": lot, "cost": bank["redeem"][lot]})
        return options

    # Банк может предлагать одну продажу всего района по нескольким адресам.
    options = []
    sold_groups = set()
    for kind in ("mortgage", "sell_building", "sell_group"):
        for lot, amount in bank[kind].items():
            tile = BOARD[lot]
            rent = game.rent(lot)
            if kind == "sell_group":
                if tile.group in sold_groups:
                    continue
                sold_groups.add(tile.group)
                rent = sum(game.rent(i) - 2 * BOARD[i].base for i in GROUPS[tile.group])
            elif kind == "sell_building":
                level = game.levels[lot]
                rent -= tile.rents[level - 1] if level > 1 else 2 * tile.base
            group = _set(lot)
            options.append({"type": kind, "lot": lot, "proceeds": amount, "lost_rent": rent,
                            "mine_in_set": sum(game.owners[i] == game.actor.id for i in group),
                            "set_size": len(group)})
    return options


def _trade_options(game, reserve):
    """Предлагаем собрать сеть или район, при нехватке денег также рассматриваем продажу."""
    player = game.actor
    legal = game.actions()
    purchases, sales = [], []
    if "offer" in legal:
        for lot in game.sale_lots(player):
            limit = game.trade_limit(player, lot) - reserve
            if limit < 1:
                continue
            data = _property(game, lot)
            if player.id in data["set_owners"]:
                equity = data["value"] - data.get("mortgage", 0)
                purchases.append({"type": "offer", "lot": lot, "price_range": [1, limit],
                                  "default_price": min(limit, equity), **data})
    if "sell" in legal:
        for lot in game.own_sale_lots(player):
            data = _property(game, lot)
            # Как у Мудрого бота, просим больше за участок из своей группы.
            equity = data["value"] - data.get("mortgage", 0)
            target = 2 * equity if data["set_owners"].count(player.id) > 1 else 3 * equity // 2
            for buyer in game.players:
                if buyer == player or buyer.out:
                    continue
                limit = game.trade_limit(buyer, lot)
                # Не предлагаем автоматически продать дешевле стоимости за вычетом залога.
                if limit >= equity and (buyer.id in data["set_owners"] or player.cash < reserve):
                    sales.append({"type": "sell", "buyer": buyer.id, "lot": lot,
                                  "price_range": [1, limit], "default_price": min(limit, target), **data})

    # В короткую сводку в первую очередь попадают сделки, завершающие набор.
    def missing(option):
        owners = option["set_owners"]
        return len(owners) - owners.count(option.get("buyer", player.id))

    return sorted(purchases, key=missing)[:3] + sorted(sales, key=missing)[:3]


def roll_options(game, reserve):
    player = game.actor
    options = []
    for lot in game.developable(player):
        tile = BOARD[lot]
        level = game.levels[lot]
        options.append({"type": "build", "lot": lot, "district": tile.group, "level": level,
                        "cost": tile.build, "rent": game.rent(lot), "next_rent": tile.rents[level + 1]})
    for lot, cost in game.bank_options()["redeem"].items():
        options.append({"type": "redeem", "lot": lot, "cost": cost, **_property(game, lot)})
    options.extend(_trade_options(game, reserve))
    return options
