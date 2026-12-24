"""Политика с обученной оценкой изменения позиции, без доступа к RNG и чужим ботам."""

import json
from functools import lru_cache
from math import isfinite
from pathlib import Path

from engine import BOARD, GROUPS

from .value import DISTRICTS, INDEX, NAMES, describe, purchase_features

MODELS = Path(__file__).with_name("models")
BUILTIN = ("pair_eff", "value", "champion", "capital_cem")


@lru_cache(maxsize=32)
def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def district(game, player, k):
    return tuple(
        -1 if game.owners[j] != player else -2 if game.mortgaged[j] else game.levels[j]
        for j in DISTRICTS[k]
    )


def replace(state, k, lot, level):
    i = DISTRICTS[k].index(lot)
    return state[:i] + (level,) + state[i + 1 :]


class ArenaBot:
    """У каждого участника своя память на одну партию. Веса общие только для чтения."""

    def __init__(self, model_path=None, reserve=None, trade=True, policy=None, station_offers=True):
        # Веб-клиент передаёт JSON. Произвольные пути доступны только локальному CLI.
        if isinstance(model_path, str):
            if model_path not in BUILTIN:
                raise ValueError("Укажите имя встроенной модели.")
            model_path = MODELS / (model_path + ".json")
        if model_path is not None and not isinstance(model_path, Path):
            raise ValueError("Ожидалось имя модели.")
        data = load(str((model_path or MODELS / "pair_eff.json").resolve()))
        if not isinstance(trade, bool) or not isinstance(station_offers, bool):
            raise TypeError("trade и station_offers должны быть логическими значениями.")
        if policy is not None and (
            not isinstance(policy, dict)
            or not all(type(x) in (float, int) and x >= 0 and isfinite(x) for x in policy.values())
        ):
            raise ValueError("Параметры стратегии должны быть конечными неотрицательными числами.")
        self.use_trade = trade
        self.station_offers = station_offers
        self.yield_lot = data.get("yield_lot", False)
        self.delta = data.get("purchase_delta")
        self.seller = {
            int(k): [
                (int(price), p, c)
                for price, (p, c, n) in sorted(table.items(), key=lambda item: int(item[0]))
                if n
            ]
            for k, table in data["seller"].items()
        }
        self.params = dict(data["policy"] if policy is None else policy)
        self.w = tuple(data["weights"][k] for k in NAMES)
        if self.w[0] <= 0 or not all(isfinite(x) for x in self.w):
            raise ValueError(
                "Для перевода оценки в деньги нужен положительный вес cash и конечные веса."
            )
        self.values = {}
        self.rejected = {}
        self.pending = None
        self.auction_key = None

    def par(self, key, default=1.0):
        return self.params.get(key, default)

    def value(self, k, state):
        """Перевод логита района в эквивалент наличных. Остальные районы сокращаются."""
        key = k, state
        if key not in self.values:
            x = describe(k, state)
            self.values[key] = sum(a * b for a, b in zip(self.w, x)) * 100 / self.w[0]
        return self.values[key]

    def spend(self, money, price):
        # Потеря последних 250 денежных единиц обходится дороже.
        reserve_loss = min(money, 250) - min(money - price, 250)
        return price + reserve_loss * self.w[1] / self.w[0] * self.par("liquidity")

    def purchase(self, g, pid, j):
        """Сколько даёт новый лот с учётом уже собранного района."""
        k = INDEX[j]
        state = district(g, pid, k)
        new = replace(state, k, j, -2 if g.mortgaged[j] else 0)
        gain = self.value(k, new) - self.value(k, state)
        n = len(state) - state.count(-1)
        if k < len(GROUPS):
            if n == len(state) - 1:
                gain *= self.par("finish")
            elif n:
                gain *= self.par("pair")
            else:
                gain *= self.par("single")
        else:
            gain *= self.par("station" if BOARD[j].kind == "station" else "utility")
        return gain

    def transfer_value(self, g, seller, j):
        k = INDEX[j]
        state = district(g, seller, k)
        return self.value(k, state) - self.value(k, replace(state, k, j, -1))

    def bid(self, g, p):
        a = g.auction
        j = a["lot"]
        # У этого варианта плана две альтернативы: купить или уступить.
        # Если денег не хватало, купить было нельзя и бот участвует в торгах.
        if self.yield_lot and g.active == p.id and p.cash >= BOARD[j].price:
            return {"type": "pass"}
        key = (g.round, g.active, j, tuple(g.owners), p.cash, tuple(g.mortgaged))
        if key != self.auction_key:
            self.auction_key = key
            self.max_price = self.purchase(g, p.id, j) * self.par("bid")
        amount = a["bid"] + 1
        if amount <= p.cash and self.spend(p.cash, amount) <= self.max_price:
            return {"type": "bid", "amount": amount}
        return {"type": "pass"}

    def reply(self, g, p):
        deal = g.trade
        j, price = deal["lot"], deal["price"]
        if deal["from"] == p.id:
            cost = price + (BOARD[j].interest if g.mortgaged[j] else 0)
            gain = self.purchase(g, p.id, j) * self.par("trade")
            ok = cost <= p.cash and gain >= self.spend(p.cash, cost)
        else:
            loss = self.transfer_value(g, p.id, j)
            gain = self.purchase(g, deal["from"], j)
            minimum = max(loss, gain) * self.par("keep")
            ok = price >= minimum
            if not ok and "counter" in g.actions():
                ask = min(int(minimum + 0.999), g.trade_limit(g.players[deal["from"]], j))
                if ask > price and ask >= minimum:
                    return {"type": "counter", "price": ask}
        return {"type": "accept" if ok else "reject"}

    def debt(self, g, p):
        options = g.bank_options()
        best = None
        for kind in ("mortgage", "sell_building", "sell_group"):
            for j, amount in options[kind].items():
                k = INDEX[j]
                state = district(g, p.id, k)
                if kind == "sell_group":
                    new = tuple(0 for _ in state)
                else:
                    new = replace(state, k, j, -2 if kind == "mortgage" else g.levels[j] - 1)
                score = (self.value(k, state) - self.value(k, new)) / amount
                if best is None or score < best[0]:
                    best = score, {"type": kind, "lot": j}
        return best[1]

    def offer(self, g, p):
        best = None
        for j in g.sale_lots(p):
            if not self.station_offers and BOARD[j].kind == "station":
                continue
            if g.mortgaged[j]:
                continue
            seller = g.owners[j]
            group = GROUPS.get(BOARD[j].group, ())
            n = sum(g.owners[t] == p.id for t in group)
            complete = bool(group) and n == len(group) - 1
            shared = any(g.owners[t] == seller and t != j for t in group)
            nominal = BOARD[j].price
            if nominal * 0.8 > p.cash:
                continue
            key = seller, j, n, shared
            refused = self.rejected.get(key, 0)
            gain = self.purchase(g, p.id, j) * self.par("trade")
            if not n:
                gain *= self.par("initiate")
            if gain <= nominal * 0.8:
                continue
            for pct, accepted, counter in self.seller[2 * complete + shared]:
                if pct <= refused:
                    continue
                price = round(nominal * pct / 100)
                if price > p.cash or price > gain:
                    break
                if g.trade_blocked(seller, j, price):
                    continue
                surplus = gain - self.spend(p.cash, price)
                # Ожидаемый выигрыш от заявки. Встречную цену оценим отдельно.
                score = surplus * (accepted + self.par("counter", 0) * counter)
                if score > 0 and (best is None or score > best[0]):
                    best = score, key, pct, {"type": "offer", "lot": j, "price": price}
        return best

    def prepare(self, g, p):
        """Выбираем лучшую доступную инвестицию с положительной оценкой или бросок."""
        # Если последняя заявка не привела к передаче лота, её цена не сработала.
        if self.pending is not None:
            key, pct = self.pending
            if g.owners[key[1]] == key[0]:
                self.rejected[key] = pct
            self.pending = None
        best = 0
        action = {"type": "roll"}
        for j in g.developable(p):
            k = INDEX[j]
            state = district(g, p.id, k)
            new = replace(state, k, j, g.levels[j] + 1)
            gain = self.value(k, new) - self.value(k, state)
            score = gain * self.par("build") - self.spend(p.cash, BOARD[j].build)
            if score > best:
                best, action = score, {"type": "build", "lot": j}
        for j, price in g.bank_options()["redeem"].items():
            k = INDEX[j]
            state = district(g, p.id, k)
            new = replace(state, k, j, 0)
            gain = self.value(k, new) - self.value(k, state)
            score = gain * self.par("redeem") - self.spend(p.cash, price)
            if score > best:
                best, action = score, {"type": "redeem", "lot": j}
        if self.use_trade and "offer" in g.actions():
            offer = self.offer(g, p)
            if offer and offer[0] > best:
                _, key, pct, action = offer
                self.pending = key, pct
        return action

    def choose_action(self, game):
        p = game.actor
        phase = game.phase
        if phase == "roll":
            return self.prepare(game, p)
        if phase == "buy":
            t = BOARD[p.pos]
            if p.cash < t.price:
                return {"type": "auction"}
            if self.delta is not None:
                # Опциональная модель разницы наград от покупки и аукциона.
                x = purchase_features(game)
                buy = sum(w * x[k] for k, w in self.delta.items()) >= 0
            else:
                buy = self.purchase(game, p.id, p.pos) * self.par("buy") >= self.spend(
                    p.cash, t.price
                )
            return {"type": "buy" if buy else "auction"}
        if phase == "auction":
            return self.bid(game, p)
        if phase == "reply":
            return self.reply(game, p)
        if phase == "debt":
            return self.debt(game, p)
        if phase == "transfer":
            j = game.trade["lot"]
            return (
                {"type": "redeem", "lot": j}
                if j in game.bank_options()["redeem"]
                else {"type": "keep_mortgage"}
            )
        raise ValueError(phase)
