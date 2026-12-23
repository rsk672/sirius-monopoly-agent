"""Наблюдения из открытой игры и короткие записи модели на одну партию."""

from engine import BOARD

MODES = ("off", "history", "adaptive", "plan")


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


def clean_note(data, secret):
    """Читаем только короткие заметки. Ошибка в них не ломает сам ход."""
    note = {}
    for key in ("plan", "hypothesis"):
        value = data.get(key)
        if (isinstance(value, str) and 0 < len(value.strip()) <= 160
                and value.strip().lower() not in ("null", "none", "roll", "pass")
                and value.isprintable() and not (secret and secret in value)
                and "sk-" not in value.lower()):
            note[key] = value.strip()
    if data.get("prediction") in ("accept", "reject", "counter"):
        note["prediction"] = data["prediction"]
    return note


class Memory:
    def __init__(self, mode):
        if mode not in MODES:
            raise ValueError(f"Режим памяти должен быть одним из {MODES}")
        self.mode = mode
        self.plan = None
        self.pending = None
        self.beliefs = {}

    def observe(self, game):
        """Сверяем прогноз с ответом на конкретную цену, даже если за столом уже другой ход."""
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
        cards = opponent_cards(game)
        for player, belief in self.beliefs.items():
            if player in cards and game.round <= belief["until"]:
                cards[player]["hypothesis"] = dict(belief)
        if cards:
            info["opponents"] = cards
        if feedback:
            info["last_reply"] = feedback
        if self.plan:
            info["plan"] = dict(self.plan)
        return info

    def remember(self, game, action, note):
        """План — намерение, которое модель пересматривает по фактическому полю."""
        if self.mode not in ("adaptive", "plan"):
            return
        if self.mode == "plan" and "plan" in note:
            text = note["plan"]
            if text == "clear":
                self.plan = None
            elif action["type"] == "roll" and not any(c.isdigit() for c in text):
                pass  # «Бросить кубики» не должно затереть конкретную цель.
            elif not self.plan or text != self.plan["text"]:
                self.plan = dict(text=text, until=game.round + 3)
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
