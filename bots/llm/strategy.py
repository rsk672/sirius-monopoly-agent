"""Цель выбирает модель. Здесь только проверка записи и сверка с открытым полем."""

from engine import GROUPS, STATIONS, UTILITIES


# Номера клеток однозначны даже на другой карте. Владелец и цена меняются.
TARGETS = {"+".join(map(str, lots)): lots for lots in (*GROUPS.values(), STATIONS, UTILITIES)}
TARGETS["capital"] = ()  # Модель может сосредоточиться на капитале без скупки группы.
TARGET_BY_LOT = {lot: target for target, lots in TARGETS.items() for lot in lots}


def progress(game, target):
    """Запрос цены ещё не означает, что право собственности перешло покупателю."""
    player = game.actor
    portfolio = [i for i, owner in enumerate(game.owners) if owner == player.id]
    rivals = [game.worth(p) for p in game.players if not p.out and p.id != player.id]
    capital = game.worth(player)
    data = dict(my_lots=portfolio, cash=player.cash, capital=capital,
                lead=capital - max(rivals, default=capital))
    if target and TARGETS[target]:
        own = [i for i in TARGETS[target] if i in portfolio]
        data.update(mine_in_group=own, active_in_group=[i for i in own if not game.mortgaged[i]],
                    levels_in_group=sum(game.levels[i] for i in own))
    return data


class Strategy:
    """Один долгосрочный приоритет. Решения по остальным активам остаются доступны."""

    def __init__(self):
        self.target = None
        self.reviewed = None
        self.alternative = None

    def review_due(self, game):
        # Между предложениями одного хода сохраняем общий ориентир.
        return self.target is None or (game.phase == "roll" and self.reviewed != game.round)

    def update(self, game, note):
        if not self.review_due(game):
            return
        target = note.get("target")
        if target in TARGETS and target != self.target and note.get("thesis"):
            self.target = target
            self.thesis = note["thesis"]
            self.since = game.round
            self.start = progress(game, target)
            self.alternative = None
        if self.target and target in ("keep", self.target):
            self.reviewed = game.round
            if note.get("alternative") and note.get("thesis"):
                self.thesis = note["thesis"]
                self.alternative = note["alternative"]

    def view(self, game):
        now = progress(game, self.target)
        data = dict(review=self.review_due(game), now=now)
        if game.phase == "buy":
            data["current_lot"] = game.actor.pos
        elif game.phase in ("reply", "auction"):
            data["current_lot"] = (game.trade or game.auction)["lot"]
        if not self.target:
            return data
        data.update(target=self.target, thesis=self.thesis, since=self.since, start=self.start)
        if self.alternative:
            data["alternative"] = self.alternative
        lots = TARGETS[self.target]
        if lots:
            missing = {i: game.owners[i] for i in lots if i not in now["mine_in_group"]}
            data["missing_owner"] = missing
            data["complete"] = not missing
            data["all_active"] = len(now["active_in_group"]) == len(lots)
            data["can_build_now"] = [i for i in game.developable(game.actor) if i in lots]
            data["last_responses"] = [
                {k: r[k] for k in ("round", "lot", "buyer", "seller", "price", "reply", "counter")}
                for r in game.trade_replies
                if r["lot"] in lots and game.actor.id in (r["seller"], r["buyer"])
            ][-3:]
        return data
