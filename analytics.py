"""Сбор метрик действий игроков во время турнирной партии.

Модуль не меняет правила игры: он только наблюдает за решениями и логами.
Все счётчики хранятся в сыром виде (числитель/знаменатель), а проценты
считаются позже в tournament.standings.
"""
from dataclasses import dataclass

from engine import BOARD
from logs import RentPaymentLog


@dataclass
class ActionMetrics:
    turns_played: int = 0
    buy_opportunities: int = 0
    buys: int = 0
    auctions_with_bid: int = 0
    auctions_won: int = 0
    trade_attempts: int = 0
    trade_successes: int = 0
    build_actions: int = 0
    rent_received: int = 0
    rent_paid: int = 0
    price_ratio_sum: float = 0.0
    price_ratio_count: int = 0
    auctions_total: int = 0


class GameAnalytics:
    """Собирает статистику одной партии по игрокам."""

    def __init__(self, player_count):
        self.players = [ActionMetrics() for _ in range(player_count)]
        self.turn_owner = None
        self.trade = None
        self.auction = None
        self._trade_seq = 0
        self._auction_seq = 0

    def start(self, game):
        self.turn_owner = game.active
        self.players[game.active].turns_played += 1

    def before_action(self, game):
        """Снимок состояния до хода и подсчёт доступных возможностей."""
        if game.phase == "buy" and "buy" in game.actions():
            self.players[game.actor.id].buy_opportunities += 1
        return {
            "phase": game.phase,
            "actor": game.actor.id,
            "trade": dict(game.trade) if game.trade else None,
            "auction": dict(game.auction) if game.auction else None,
        }

    def after_action(self, game, snapshot, action):
        """Обновляет счётчики после успешно применённого действия."""
        kind = action.get("type")
        actor_id = snapshot["actor"]
        stats = self.players[actor_id]

        if kind == "buy":
            stats.buys += 1
        elif kind == "build":
            stats.build_actions += 1

        self._record_trade(snapshot, action, stats)
        self._record_auction(game, snapshot, action)

        # Ход засчитываем при смене активного игрока. Дополнительный бросок
        # за дубль не меняет active и поэтому не создаёт новый ход.
        if game.phase != "end" and game.active != self.turn_owner:
            self.turn_owner = game.active
            self.players[self.turn_owner].turns_played += 1

    def collect_log(self, entry):
        """Рента приходит структурированным событием, без разбора текста."""
        if isinstance(entry, RentPaymentLog):
            self.players[entry.player.id].rent_paid += entry.cost
            self.players[entry.to.id].rent_received += entry.cost

    def _record_trade(self, snapshot, action, stats):
        kind = action.get("type")
        trade_before = snapshot["trade"]

        if kind in ("offer", "sell"):
            self._trade_seq += 1
            lot = action.get("lot")
            self.trade = {
                "id": self._trade_seq,
                "initiator": snapshot["actor"],
                "last_attempt": snapshot["actor"],
                "lot": lot,
                "nominal": BOARD[lot].price if lot is not None else 0,
                "price": action.get("price", 0),
            }
            stats.trade_attempts += 1
            return

        if kind == "counter":
            stats.trade_attempts += 1
            if self.trade is None:
                # На случай нестандартного потока: контекст восстанавливаем
                # по снимку, а последним предложением считаем текущего игрока.
                self.trade = {
                    "id": None,
                    "initiator": None,
                    "last_attempt": snapshot["actor"],
                    "lot": trade_before.get("lot") if trade_before else None,
                    "nominal": (BOARD[trade_before["lot"]].price
                                if trade_before and trade_before.get("lot") is not None else 0),
                    "price": action.get("price", 0),
                }
            self.trade["last_attempt"] = snapshot["actor"]
            self.trade["price"] = action.get("price", self.trade["price"])
            return

        if kind == "accept":
            if self.trade is not None:
                winner = self.trade["last_attempt"]
                if winner is not None:
                    self.players[winner].trade_successes += 1
            if trade_before is not None:
                buyer = trade_before["from"]
                lot = trade_before["lot"]
                nominal = BOARD[lot].price
                if nominal:
                    self.players[buyer].price_ratio_sum += trade_before["price"] / nominal
                    self.players[buyer].price_ratio_count += 1
            self.trade = None
            return

        if kind == "reject" and trade_before is not None:
            self.trade = None

    def _record_auction(self, game, snapshot, action):
        kind = action.get("type")
        phase = snapshot["phase"]
        actor_id = snapshot["actor"]

        if kind == "auction":
            self._auction_seq += 1
            lot = game.players[actor_id].pos
            self.auction = {
                "id": self._auction_seq,
                "lot": lot,
                "nominal": BOARD[lot].price,
                "bidders": set(),
            }
            # Если аукцион сразу закончился без ставок, учитывать нечего.
            if game.phase != "auction":
                self.auction = None
            return

        if phase != "auction" or kind not in ("bid", "pass"):
            return

        if self.auction is None:
            # Страховка для нестандартного входа в середину аукциона.
            lot = snapshot["auction"]["lot"] if snapshot["auction"] else None
            self.auction = {
                "id": None,
                "lot": lot,
                "nominal": BOARD[lot].price if lot is not None else 0,
                "bidders": set(),
            }
        if kind == "bid":
            self.auction["bidders"].add(actor_id)

        if game.phase != "auction":
            self._finish_auction(snapshot, action, actor_id)

    def _finish_auction(self, snapshot, action, actor_id):
        auction = self.auction
        if auction is None:
            return
        state = snapshot["auction"] or {}
        if action.get("type") == "bid":
            final_leader = actor_id
            final_bid = action.get("amount", state.get("bid", 0) + 10)
        else:
            final_leader = state.get("leader", -1)
            final_bid = state.get("bid", 0)

        # Знаменатель auction_success_rate — все аукционы партии,
        # включая те, в которых игрок не делал ставок.
        for stats in self.players:
            stats.auctions_total += 1
        for player_id in auction["bidders"]:
            self.players[player_id].auctions_with_bid += 1
        if final_leader is not None and final_leader >= 0:
            self.players[final_leader].auctions_won += 1
            nominal = auction["nominal"]
            if nominal:
                self.players[final_leader].price_ratio_sum += final_bid / nominal
                self.players[final_leader].price_ratio_count += 1
        self.auction = None


def ratio(numerator, denominator):
    """Процент или None, если наблюдений не было."""
    return numerator / denominator if denominator else None
