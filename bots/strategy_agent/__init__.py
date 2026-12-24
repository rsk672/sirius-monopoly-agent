"""Адаптивный Стратег и стратегии с готовыми планами для сравнения."""

import json
from copy import deepcopy
from pathlib import Path

from .market import MarketBot
from .negotiator import StrategyAgent
from .scout import KINDS

PROFILES = json.loads(Path(__file__).with_name("profiles.json").read_text(encoding="utf-8"))
ROSTER = {"arena": "A", "math": "M", "experienced": "E", "build": "B"}
PEERS = {"strategy_sonnet", "strategy_auto", "scout"}


def profile_for(known):
    """Фиксированное правило выбора ближайшего изученного состава."""
    if "A" in known and "E" in known:
        return "XAE"
    if "A" in known:
        return "XAMB"
    if "B" in known:
        return "XEMB"
    return "XEM"


class SonnetStrategy:
    mode = "hybrid"

    def __init__(self):
        self.player = None

    def prepare(self, game, me, table=None, plan=None):
        """В симуляторе можно явно выбрать состав и проверить новый план."""
        rivals = {p.id: getattr(p, "strategy_code", None) for p in game.players if p.id != me.id}
        self.table = table or profile_for({ROSTER.get(code) for code in rivals.values()})
        profile = PROFILES[self.table]
        rules = deepcopy(profile["base"])
        if plan is None:
            plan = {} if self.mode == "base_only" else profile[self.mode]
        plan = deepcopy(plan)
        handles = {}
        for seat, code in rivals.items():
            role = ROSTER.get(code)
            if role in profile["names"]:
                handles[seat] = profile["names"][role]
            elif game.players[seat].kind == "human":
                # Одинаковая пробная цена для всех трёх вариантов.
                handles[seat] = "guest"
                plan.setdefault("ask", {})["guest"] = {"single": [150, 150]}
            elif code in PEERS:
                # В прямом сравнении варианты стратегии не торгуют между собой.
                handles[seat] = "peer"
                rules["peer"] = dict.fromkeys(KINDS, 0)
            else:
                handles[seat] = "other"
        aliases = set(profile["names"].values()) | set(handles.values())
        self.player = MarketBot(rules, handles, aliases, plan)

    def choose_action(self, game):
        if self.player is None:
            self.prepare(game, game.actor)
        return self.player.choose_action(game)


class AutoStrategy(SonnetStrategy):
    """Тот же исполнитель, план получен численным поиском."""

    mode = "numeric"


class ScoutStrategy(SonnetStrategy):
    """Базовые покупки, без изученного плана перепродаж."""

    mode = "base_only"
