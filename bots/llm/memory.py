"""Наблюдения из открытой игры и короткие записи модели на одну партию."""

from engine import BOARD, GROUPS
from bots.llm.strategy import Strategy, TARGETS

MODES = ("off", "history", "adaptive", "plan", "strategy", "planner")
ADAPTIVE_MODES = ("adaptive", "plan", "strategy", "planner")


def opponent_cards(game):
    """Одна карточка на живого соперника. Повтор той же цены не добавляет голоса."""
    cards = {}
    for p in game.players:
        if p.out or p.id == game.actor.id:
            continue
        card = {}
        # Различаем контексты, иначе поток одинаковых отказов вытеснит встречную цену.
        examples = {}
        for r in reversed(game.trade_replies):
            if r["actor"] != p.id:
                continue
            key = (r["role"], r["last"], r["mortgaged"], r["reply"])
            if key in examples:
                continue
            t = BOARD[r["lot"]]
            example = dict(id=r["id"], lot=r["lot"], role=r["role"], last=r["last"],
                           price=r["price"], nominal=t.price, reply=r["reply"])
            if r["counter"]:
                example["counter"] = r["counter"]
            if r["mortgaged"]:
                example["mortgaged"] = True
            examples[key] = example
            if len(examples) == 5:
                break
        if examples:
            card["replies"] = list(examples.values())
        wins = [a for a in game.auction_sales if a["buyer"] == p.id]
        if wins:
            card["last_auction"] = dict(**wins[-1], nominal=BOARD[wins[-1]["lot"]].price)
        if card:
            cards[p.id] = card
    return cards


PLAN_FIELDS = ("objective", "next_step", "alternative", "reconsider_if")


def _text(value, secret):
    return (isinstance(value, str) and 0 < len(value.strip()) <= 160
            and value.strip().lower() not in ("null", "none", "roll", "pass")
            and value.isprintable() and not (secret and secret in value)
            and "sk-" not in value.lower())


def clean_note(data, secret):
    """Читаем только короткие заметки. Ошибка в них не ломает сам ход."""
    note = {}
    target = data.get("target")
    if target == "keep":
        note["target"] = target
    elif isinstance(target, str) and target in TARGETS and _text(data.get("thesis"), secret):
        note.update(target=target, thesis=data["thesis"].strip())
    for key in ("plan", "hypothesis"):
        value = data.get(key)
        if _text(value, secret):
            note[key] = value.strip()
    plan = data.get("plan")
    if isinstance(plan, dict) and all(_text(plan.get(k), secret) for k in PLAN_FIELDS):
        lots = plan.get("target_lots")
        if (isinstance(lots, list) and len(lots) <= 4 and
                all(type(i) is int and 0 <= i < len(BOARD) and
                    BOARD[i].kind in ("lot", "station", "utility") for i in lots)):
            note["plan"] = {k: plan[k].strip() for k in PLAN_FIELDS}
            note["plan"]["target_lots"] = list(dict.fromkeys(lots))
    if data.get("prediction") in ("accept", "reject", "counter"):
        note["prediction"] = data["prediction"]
    return note


class Memory:
    def __init__(self, mode):
        if mode not in MODES:
            raise ValueError(f"Режим памяти должен быть одним из {MODES}")
        self.mode = mode
        self.strategy = Strategy() if mode in ("strategy", "planner") else None
        self.plan = None
        self.pending = None
        self.beliefs = {}
        self.last_id = 0
        self.responses = {}
        self.my_offers = {}
        self.station_sales = {}
        self.demand = {}
        self.samples = {}
        self.declined = {}
        self.recent = []

    def record(self, game, action):
        """Короткая квитанция своего хода. Одна запись на решение, без автоматических ставок."""
        if self.mode == "off":
            return
        kind = action["type"]
        item = {"round": game.round, **action}
        if kind in ("offer", "sell", "counter"):
            item["quote"] = game.quote_id + 1
        if kind in ("accept", "reject", "counter"):
            trade = game.trade
            item.update(lot=trade["lot"], buyer=trade["from"], seller=trade["to"])
            item.setdefault("price", trade["price"])
        if kind in ("buy", "auction"):
            item["lot"] = game.actor.pos
            item["nominal"] = BOARD[game.actor.pos].price
        if kind in ("limit", "pass"):
            item["lot"] = game.auction["lot"]
        if kind in ("mortgage", "redeem", "sell_building", "sell_group"):
            lot = action["lot"]
            amount = game.bank_options()[kind][lot]
            item["cash_delta"] = -amount if kind == "redeem" else amount
            item["capital_delta"] = -BOARD[lot].interest if kind == "mortgage" else (
                0 if kind == "redeem" else -amount
            )
        self.recent.append(item)
        self.recent = self.recent[-6:]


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
            if self.mode in ADAPTIVE_MODES:
                self._track_refusal(game.actor.id, r)
                key = tuple(r[k] for k in ("buyer", "seller", "role", "lot", "price", "last", "mortgaged"))
                self.samples[key] = dict(r)
            # Публичное предложение — признак интереса, но не обещание купить позже.
            if r["role"] == "seller" and r["buyer"] != game.actor.id:
                self.demand[r["lot"], r["buyer"]] = dict(
                    lot=r["lot"], buyer=r["buyer"], round=r["round"], bid=r["price"],
                    seller=r["seller"], reply=r["reply"], counter=r["counter"])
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
            if r["buyer"] == game.actor.id:
                key = (r["seller"], r["lot"])
                self.my_offers[key] = {k: r[k] for k in ("round", "price", "reply", "counter")}
            # Не смешиваем продажи заложенных участков и обычных.
            if r["mortgaged"]:
                continue
            bucket = "last_plot" if r["last"] else "other_plot"
            rows = self.responses.setdefault((r["seller"], bucket), {})
            # Для повторных предложений учитываем только последний ответ на те же условия.
            rows[r["buyer"], r["lot"], r["price"]] = r["reply"]

    def _market_context(self, game, cards):
        for seller, prices in self.station_sales.items():
            if seller != game.actor.id and not game.players[seller].out:
                cards.setdefault(seller, {})["station_prices"] = dict(prices)
        for (seller, bucket), rows in self.responses.items():
            if game.players[seller].out:
                continue
            facts = {"lots": len({lot for _, lot, _ in rows})}
            for reply in ("accept", "reject", "counter"):
                facts[reply] = sum(v == reply for v in rows.values())
            rejected = [round(100 * price / BOARD[lot].price)
                        for (_, lot, price), v in rows.items() if v == "reject"]
            if rejected:
                facts["max_rejected_pct_nominal"] = max(rejected)
            cards.setdefault(seller, {})[bucket] = facts
        for (seller, lot), response in self.my_offers.items():
            if game.owners[lot] == seller and not game.players[seller].out:
                cards.setdefault(seller, {}).setdefault("my_last_offers", {})[lot] = dict(response)


    def observe(self, game):
        """Сверяем прогноз с ответом на конкретную цену, даже если за столом уже другой ход."""
        self._update_market(game)
        if self.plan and game.round > self.plan["until"]:
            self.plan = None
        if not self.pending:
            return None
        expected = self.pending
        if game.quote_id < expected["id"]:
            return None
        self.pending = None
        for r in reversed(game.trade_replies):
            if r["id"] != expected["id"]:
                continue
            if any(r[k] != expected[k] for k in ("actor", "lot", "price", "role", "buyer", "seller")):
                return None
            outcome = dict(**expected, actual=r["reply"], counter=r["counter"])
            if "prediction" in expected:
                outcome["correct"] = expected["prediction"] == r["reply"]
            if outcome.get("correct") is False:
                self.beliefs.pop(r["actor"], None)
            elif "hypothesis" in expected:
                self.beliefs[r["actor"]] = dict(text=expected["hypothesis"], event=r["id"],
                                                 until=game.round + 3)
            return outcome
        return None

    def context(self, game, feedback):
        if self.mode == "off":
            return {}
        info = {"mode": self.mode}
        if self.strategy:
            info["strategy"] = self.strategy.view(game)
        if self.recent:
            replies = {r["id"]: r for r in game.trade_replies}
            info["recent"] = []
            for item in self.recent:
                row = item.copy()
                reply = replies.get(row.pop("quote", None))
                if reply:
                    row["reply"] = reply["reply"]
                    if reply["counter"]:
                        row["counter"] = reply["counter"]
                info["recent"].append(row)
        self._update_market(game)
        cards = opponent_cards(game)
        self._market_context(game, cards)
        for player, belief in self.beliefs.items():
            if player in cards and game.round <= belief["until"]:
                cards[player]["hypothesis"] = dict(belief)
        if cards:
            info["opponents"] = cards
        if self.declined and game.phase == "roll":
            rows = self._recent_refusals(game)
            if rows:
                info["declined"] = rows
        # Учитываем и заявки между двумя соперниками, даже если сами не торговались.
        open_bids = [r for (lot, buyer), r in self.demand.items()
                     if game.owners[lot] >= 0 and game.owners[lot] != buyer
                     and not game.players[buyer].out and r["reply"] != "accept"]
        if open_bids:
            info["past_bids"] = sorted(open_bids, key=lambda x: -x["round"])[:4]
        if feedback:
            info["last_reply"] = feedback
        if self.plan:
            info["plan"] = dict(self.plan)
            if "target_lots" in self.plan:
                info["plan"]["owners_now"] = {i: game.owners[i] for i in self.plan["target_lots"]}
        return info

    def remember(self, game, action, note):
        """План — намерение, которое модель пересматривает по фактическому полю."""
        if self.mode not in ADAPTIVE_MODES:
            return
        if self.strategy:
            self.strategy.update(game, note)
        if self.mode == "plan" and "plan" in note:
            value = note["plan"]
            if value == "clear":
                self.plan = None
            else:
                # Старые записи и ответы без строгой схемы могут быть строками.
                new = value if isinstance(value, dict) else {"text": value}
                if not self.plan or any(self.plan.get(k) != v for k, v in new.items()):
                    self.plan = dict(new, until=game.round + 3)
        kind = action["type"]
        if kind not in ("offer", "sell", "counter"):
            return
        me = game.actor.id
        if kind == "counter":
            buyer, seller, lot = game.trade["from"], me, game.trade["lot"]
        else:
            lot = action["lot"]
            buyer = me if kind == "offer" else action["buyer"]
            seller = game.owners[lot]
        role = "seller" if kind == "offer" else "buyer"
        self.pending = dict(id=game.quote_id + 1, buyer=buyer, seller=seller, lot=lot,
                            actor=seller if role == "seller" else buyer, role=role, price=action["price"])
        for k in ("prediction", "hypothesis"):
            if k in note and not (k == "prediction" and role == "buyer" and note[k] == "counter"):
                self.pending[k] = note[k]
