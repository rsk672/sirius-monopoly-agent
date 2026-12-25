"""Публичные ответы за партию. Модель видит сводку и может запросить профиль."""

from engine import BOARD, GROUPS
from bots.llm.strategy import Strategy

MODES = ("off", "adaptive", "planner")


class Memory:
    def __init__(self, mode):
        if mode not in MODES:
            raise ValueError(f"Режим памяти должен быть одним из {MODES}")
        self.mode = mode
        self.strategy = Strategy() if mode == "planner" else None
        self.pending = None
        self.last_id = 0
        self.responses = {}
        self.station_sales = {}
        self.samples = {}
        self.declined = {}

    def _track_refusal(self, me, r):
        """Лучшие для адресата условия, которые он уже отверг. Это наблюдение, не лимит."""
        lot = r["lot"]
        if r["reply"] == "accept":
            # После смены владельца старые переговоры по этому активу закончены.
            self.declined = {key: v for key, v in self.declined.items() if key[0] != lot}
            return
        if r["reply"] != "reject" or r["actor"] == me or me not in (r["seller"], r["buyer"]):
            return
        buying = me == r["buyer"]
        key = (lot, r["actor"], buying, r["mortgaged"], r["last"])
        row = self.declined.get(key)
        if row is None:
            row = self.declined[key] = dict(lot=lot, partner=r["actor"], times=0,
                                            my_action="offer" if buying else "sell")
        row["times"] += 1
        row["last_round"] = r["round"]
        better = max if buying else min
        if better(row.get("price", r["price"]), r["price"]) == r["price"]:
            row.update(price=r["price"], round=r["round"])

    def _recent_refusals(self, game):
        me = game.actor.id
        rows = []
        for (lot, other, buying, pledged, last), row in self.declined.items():
            buyer, seller = (me, other) if buying else (other, me)
            if game.players[other].out or game.owners[lot] != seller or pledged != game.mortgaged[lot]:
                continue
            group = GROUPS.get(BOARD[lot].group, ())
            completes = bool(group) and all(game.owners[k] == buyer for k in group if k != lot)
            if last == completes:
                rows.append(dict(row))
        return sorted(rows, key=lambda x: -x["last_round"])[:8]

    def _update_market(self, game):
        """У движка скользящее окно. Сохраняем увиденные публичные ответы за партию."""
        if self.mode == "off":
            return
        for r in game.trade_replies:
            if r["id"] <= self.last_id:
                continue
            self.last_id = r["id"]
            # У одинаковых условий один голос. Сохраняем роль и состояние на момент ответа.
            self._track_refusal(game.actor.id, r)
            key = tuple(r[k] for k in ("buyer", "seller", "role", "lot", "price", "last", "mortgaged"))
            self.samples[key] = dict(r)
            if not r["mortgaged"] and BOARD[r["lot"]].kind == "station":
                seller = r["seller"]
                prices = self.station_sales.setdefault(seller, {})
                if r["reply"] == "accept":
                    prices["sold"] = r["price"]
                elif r["role"] == "seller":
                    if r["counter"]:
                        prices["asked"] = r["counter"]
                    else:
                        prices["refused"] = r["price"]
            if r["role"] != "seller" or r["actor"] == game.actor.id:
                continue
            if r["last"] and not r["mortgaged"]:
                rows = self.responses.setdefault(r["seller"], {})
                rows[r["buyer"], r["lot"], r["price"]] = r["reply"]

    def _opponents(self, game):
        cards = {}
        # Сначала в сводке идут участники недавних торгов.
        recent = {r["actor"] for r in game.trade_replies}
        recent.update(sale["buyer"] for sale in game.auction_sales)
        for player in sorted(game.players, key=lambda p: p.id not in recent):
            if player.out or player.id == game.actor.id:
                continue
            card = {}
            if player.id in self.station_sales:
                card["station_prices"] = dict(self.station_sales[player.id])
            if player.id in self.responses:
                replies = self.responses[player.id].values()
                card["last_plot"] = {k: sum(v == k for v in replies) for k in ("accept", "reject", "counter")}
            if card:
                cards[player.id] = card
        return cards

    def observe(self, game):
        """Ищем ответ на своё предложение по номеру, даже если ход уже сменился."""
        self._update_market(game)
        if self.pending is None:
            return None
        for r in reversed(game.trade_replies):
            if r["id"] == self.pending:
                self.pending = None
                return dict(lot=r["lot"], price=r["price"], actual=r["reply"], counter=r["counter"])
        return None

    def context(self, game, feedback):
        if self.mode == "off":
            return {}
        info = dict(mode=self.mode, opponents=self._opponents(game))
        if self.strategy:
            info["strategy"] = self.strategy.view(game)
        if self.declined and game.phase == "roll":
            rows = self._recent_refusals(game)
            if rows:
                info["declined"] = rows
        if feedback:
            info["last_reply"] = feedback
        return info

    def remember(self, game, action, note):
        if self.mode == "off":
            return
        if self.strategy:
            self.strategy.update(game, note)
        if action["type"] in ("offer", "sell", "counter"):
            self.pending = game.quote_id + 1
