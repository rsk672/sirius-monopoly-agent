"""Публичные данные и множество решений, без оценки их привлекательности."""

from dataclasses import asdict
from engine import BOARD, ROUND_LIMIT


def snapshot(game):
    """Только открытые поля. Никаких ссылок на Game, RNG, имён или кода соперников."""
    return dict(
        me=game.actor.id,
        active=game.active,
        round=game.round,
        limit=ROUND_LIMIT,
        phase=game.phase,
        dice=list(game.dice or ()),
        doubles=game.doubles,
        stock=game.stock(),
        trade_count=game.trade_count,
        players=[
            dict(
                id=p.id, pos=p.pos, cash=p.cash, out=p.out, jail=p.jail, release_cards=len(p.tokens)
            )
            for p in game.players
        ],
        deeds=[
            dict(
                id=i,
                kind=t.kind,
                price=t.price,
                group=t.group,
                build=t.build,
                rents=t.rents,
                mortgage=t.mortgage,
                interest=t.interest,
            )
            for i, t in enumerate(BOARD)
        ],
        owners=list(game.owners),
        levels=list(game.levels),
        mortgaged=list(game.mortgaged),
        auction=(
            {**game.auction, "dropped": list(game.auction["dropped"])} if game.auction else None
        ),
        trade=dict(game.trade) if game.trade else None,
        debt=(
            {k: game.debts[0][k] for k in ("payer", "recipient", "amount")} if game.debts else None
        ),
    )


def board(view):
    return [
        dict(
            id=i,
            **asdict(t),
            owner=view["owners"][i],
            level=view["levels"][i],
            mortgaged=view["mortgaged"][i],
        )
        for i, t in enumerate(BOARD)
    ]


def menu(game, *, llm_debt=False, llm_redeem=False):
    """Доступные варианты; конкретную цену не вычисляем за игрока."""
    p = game.actor
    out = []

    def add(kind, **data):
        out.append(dict(id=len(out), action=kind, **data))

    for k in game.actions():
        if k == "bid":
            if game.auction["bid"] < p.cash:
                add("limit", lot=game.auction["lot"], amount=[game.auction["bid"] + 1, p.cash])
        elif k in ("sell_group", "sell_building", "mortgage", "redeem"):
            if not (
                (k == "redeem" and llm_redeem)
                or (k != "redeem" and game.phase == "debt" and llm_debt)
            ):
                continue
            for i, money in game.bank_options()[k].items():
                add(k, lot=i, bank_amount=money)
        elif k == "build":
            for i in game.developable(p):
                add(k, lot=i, cost=BOARD[i].build)
        elif k == "offer":
            for i in game.sale_lots(p):
                hi = game.trade_limit(p, i)
                lo = game.sent_trades.get((game.owners[i], i), 0) + 1
                if lo <= hi:
                    add(k, lot=i, price=[lo, hi])
        elif k == "sell":
            for i in game.own_sale_lots(p):
                for other in game.players:
                    hi = game.trade_limit(other, i)
                    previous = game.sent_trades.get((p.id, i, other.id))
                    if previous is not None:
                        hi = min(hi, previous - 1)
                    if other != p and not other.out and hi >= 1:
                        add(k, lot=i, buyer=other.id, price=[1, hi])
        elif k == "counter":
            t = game.trade
            add(k, price=[t["price"] + 1, game.trade_limit(game.players[t["from"]], t["lot"])])
        else:
            add(k)
    return out


def resolve(reply, options):
    """Идентификатор закрепляет вид, лот и адресата. Параметры только внутри диапазона."""
    if (
        not isinstance(reply, dict)
        or type(reply.get("id")) is not int
        or not 0 <= reply["id"] < len(options)
    ):
        raise ValueError("Нет такого идентификатора действия.")
    o = options[reply["id"]]
    action = {"type": o["action"], **{k: o[k] for k in ("lot", "buyer") if k in o}}
    needed = {k for k in ("price", "amount") if k in o}
    if set(reply) != {"id"} | needed:
        raise ValueError("Неверные параметры действия.")
    for k in needed:
        value = reply[k]
        if type(value) is not int or not o[k][0] <= value <= o[k][1]:
            raise ValueError("Сумма вне диапазона.")
        action[k] = value
    return action
