"""Цель выбирает модель. Здесь только проверка записи и сверка с открытым полем."""

from engine import GROUPS, STATIONS, UTILITIES


# Номера клеток однозначны даже на другой карте. Владелец и цена меняются.
TARGETS = {"+".join(map(str, lots)): lots for lots in (*GROUPS.values(), STATIONS, UTILITIES)}
TARGETS["capital"] = ()  # Модель может сосредоточиться на капитале без скупки группы.


class Strategy:
    """Цель и её последнее обоснование модель может обновить один раз за раунд."""

    def __init__(self):
        self.target = None
        self.reviewed = None

    def review_due(self, game):
        return self.target is None or (game.phase == "roll" and self.reviewed != game.round)

    def update(self, game, note):
        if not self.review_due(game):
            return
        target = note.get("target")
        if target in TARGETS and target != self.target and note.get("thesis"):
            self.target = target
            self.thesis = note["thesis"]
        if self.target and target in ("keep", self.target):
            self.reviewed = game.round

    def view(self, game):
        data = dict(review=self.review_due(game))
        if self.target:
            data.update(target=self.target, thesis=self.thesis)
            data["last_responses"] = [
                {k: r[k] for k in ("round", "lot", "buyer", "seller", "price", "reply", "counter")}
                for r in game.trade_replies if r["lot"] in TARGETS[self.target]
                and game.actor.id in (r["seller"], r["buyer"])
            ][-3:]
        return data
