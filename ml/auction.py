"""Аукционная стратегия ML-бота (раздел 6 ТЗ).

Модуль реализует приближённую итерационную оценку максимальных ставок и
прогнозирование аукциона поверх существующих правил движка:

* начальные максимальные ставки ``B_i^(0)``: сравнение покупки лота за цену
  ``b`` с отказом (лот остаётся свободным);
* две итерации уточнения ``B_i^(1)`` и ``B_i^(2)``: сравнение собственной
  покупки с ситуацией, когда лот приобретает сильнейший из остальных
  участников по предыдущим ставкам;
* прогноз трёх состояний (прямая покупка, победа нашего бота на аукционе,
  победа соперника) и выбор между прямой покупкой и аукционом;
* фактическое участие в аукционе шагом +10 с ограничением рассчитанной
  максимальной ставкой.

Для каждой проверки цены создаётся независимая копия партии, лот передаётся
рассматриваемому игроку, цена списывается с него, а при нехватке наличных
применяется жадный алгоритм получения средств из ``ml.actions``. После этого
заново считаются все 23 признака каждого активного игрока и вероятность
победы по общей Softmax-модели. Исходная партия никогда не изменяется.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from engine import BOARD, Game
from ml.actions import CannotRaiseFundsError, plan_funding, win_probability
from ml.features import PROPERTY_KINDS, total_reserves
from ml.snapshot import copy_game

MIN_AUCTION_BID = 10
AUCTION_BID_STEP = 10
FORECAST_MARKUP = 5

SCENARIO_DIRECT = "direct_purchase"
SCENARIO_BOT_WINS = "bot_wins_auction"
SCENARIO_OPPONENT_WINS = "opponent_wins_auction"


@dataclass(frozen=True)
class AuctionBidRounds:
    """Три расчёта максимальных ставок: B^(0), B^(1) и B^(2)."""

    initial: dict[int, int]
    first_refinement: dict[int, int]
    second_refinement: dict[int, int]

    @property
    def final(self) -> dict[int, int]:
        return dict(self.second_refinement)


@dataclass(frozen=True)
class AuctionScenario:
    """Одно из трёх прогнозируемых состояний аукциона."""

    name: str
    valid: bool
    buyer_id: int | None
    price: int | None
    probability: float | None
    reason: str | None = None


@dataclass(frozen=True)
class AuctionForecast:
    """Прогноз аукциона и выбранное действие при свободном лоте."""

    lot: int
    bank_price: int
    bot_id: int
    max_bids: dict[int, int]
    direct_purchase: AuctionScenario
    bot_wins_auction: AuctionScenario
    opponent_wins_auction: AuctionScenario
    chosen_strategy: str
    chosen_action: dict[str, Any]

    @property
    def scenarios(self) -> tuple[AuctionScenario, ...]:
        return (
            self.direct_purchase,
            self.bot_wins_auction,
            self.opponent_wins_auction,
        )


# ---------------------------------------------------------------------------
# Проверка лота, финансовые возможности и гипотетическая покупка
# ---------------------------------------------------------------------------

def resolve_auction_lot(game: Game, lot: int | None = None) -> int:
    """Определить свободный лот аукциона и проверить его корректность."""
    if lot is None:
        if game.phase == "auction" and game.auction is not None:
            lot = game.auction.get("lot")
        else:
            # В фазе покупки активный игрок только что встал на свободный лот.
            lot = game.actor.pos
    if type(lot) is not int or not 0 <= lot < len(BOARD):
        raise ValueError("Некорректный номер лота аукциона.")
    if BOARD[lot].kind not in PROPERTY_KINDS:
        raise ValueError("Аукцион возможен только для недвижимости.")
    if game.owners[lot] != -1:
        raise ValueError("Лот аукциона должен быть свободным.")
    return lot


def financial_capacity(game: Game, player) -> int:
    """Максимальная сумма, доступная игроку с учётом продаж и залогов.

    Используется признак полной ликвидности: наличные, доступный сейчас
    залог и дополнительные средства после продажи построек и залога
    освободившихся объектов. Это верхняя граница допустимой ставки.
    """
    if player.out:
        return 0
    return max(0, total_reserves(game, player))


def _capacity_for_id(game: Game, player_id: int) -> int:
    if type(player_id) is not int or not 0 <= player_id < len(game.players):
        raise ValueError("Некорректный номер игрока.")
    return financial_capacity(game, game.players[player_id])


def simulate_acquisition(
    model,
    game: Game,
    player_id: int,
    lot: int,
    price: int,
) -> Game:
    """Вернуть копию партии после гипотетического получения лота за цену.

    Если наличных не хватает, сначала на копии выполняется жадный алгоритм
    получения необходимых средств (``plan_funding``) по законным правилам
    банка. Затем лот передаётся игроку, а цена списывается с его баланса.
    Отрицательный баланс не допускается; при невозможности собрать сумму
    возбуждается ``CannotRaiseFundsError``. Исходная партия не меняется.
    """
    if type(player_id) is not int or not 0 <= player_id < len(game.players):
        raise ValueError("Некорректный номер игрока.")
    if game.players[player_id].out:
        raise ValueError("Выбывший игрок не может участвовать в аукционе.")
    lot = resolve_auction_lot(game, lot)
    if type(price) is not int or price < 0:
        raise ValueError("Цена аукциона должна быть неотрицательным целым.")

    clone = copy_game(game)
    if price > clone.players[player_id].cash:
        funding_game = copy_game(game)
        # Банковские операции в движке доступны в фазах roll/buy/debt/
        # transfer и адресованы текущему активному игроку. Для расчёта
        # покупателя создаём служебную позицию его хода только на копии.
        funding_game.phase = "roll"
        funding_game.active = player_id
        steps = plan_funding(model, funding_game, price)
        for action in steps:
            if not funding_game.apply(action):
                raise RuntimeError(
                    "Законная операция получения средств отклонена движком: "
                    f"{action!r}."
                )
        if funding_game.players[player_id].cash < price:
            raise CannotRaiseFundsError(
                "Не удалось получить необходимую для аукциона сумму."
            )
        # Возвращаем исходную фазу и активного игрока, чтобы состояние
        # позиции после гипотетического приобретения отличалось только
        # собственностью, балансами и залогами.
        funding_game.phase = game.phase
        funding_game.active = game.active
        clone = funding_game

    if clone.players[player_id].cash < price:
        raise CannotRaiseFundsError(
            "Недостаточно средств для оплаты цены аукциона."
        )
    clone.players[player_id].cash -= price
    clone.owners[lot] = player_id
    clone.levels[lot] = 0
    clone.mortgaged[lot] = False
    return clone


# ---------------------------------------------------------------------------
# Кэширующий вычислитель вероятностей для аукционной позиции
# ---------------------------------------------------------------------------

class _AuctionEvaluator:
    """Кэш вероятностей для одной исходной позиции и одного лота."""

    def __init__(self, model, game: Game, lot: int) -> None:
        self.model = model
        self.game = game
        self.lot = lot
        self.active_ids = [p.id for p in game.players if not p.out]
        self._free_cache: dict[int, float] = {}
        self._capacity_cache: dict[int, int] = {}
        self._acquisition_cache: dict[tuple[int, int, int], float | None] = {}

    def free_probability(self, player_id: int) -> float:
        if player_id not in self._free_cache:
            self._free_cache[player_id] = float(
                win_probability(self.model, self.game, player_id)
            )
        return self._free_cache[player_id]

    def capacity(self, player_id: int) -> int:
        if player_id not in self._capacity_cache:
            self._capacity_cache[player_id] = _capacity_for_id(
                self.game, player_id
            )
        return self._capacity_cache[player_id]

    def acquisition_probability(
        self,
        buyer_id: int,
        price: int,
        target_id: int,
    ) -> float | None:
        key = (buyer_id, price, target_id)
        if key not in self._acquisition_cache:
            if price > self.capacity(buyer_id):
                probability = None
            else:
                try:
                    clone = simulate_acquisition(
                        self.model, self.game, buyer_id, self.lot, price,
                    )
                except CannotRaiseFundsError:
                    probability = None
                else:
                    probability = float(
                        win_probability(self.model, clone, target_id)
                    )
            self._acquisition_cache[key] = probability
        return self._acquisition_cache[key]


# ---------------------------------------------------------------------------
# Порядок разрешения ничьих и итерации максимальных ставок
# ---------------------------------------------------------------------------

def auction_bid_order(game: Game) -> list[int]:
    """Порядок обхода участников, соответствующий ``Game._next_bidder``.

    В активном аукционе обход начинается с ``auction['next']``; при переходе
    к аукциону из фазы покупки движок первым рассматривает игрока после
    текущего активного. Первый в этом порядке участник при равных
    максимальных ставках имеет приоритет (его максимальная ставка уже не
    может быть перебита более высокой ставкой соперника).
    """
    count = len(game.players)
    if count == 0:
        return []
    if game.phase == "auction" and game.auction is not None:
        start = int(game.auction.get("next", 0))
    else:
        start = (game.active + 1) % count
    order = []
    for offset in range(count):
        player_id = (start + offset) % count
        if not game.players[player_id].out:
            order.append(player_id)
    return order


def resolve_highest_bidder(
    game: Game,
    bids: dict[int, int],
    candidates: Iterable[int] | None = None,
) -> int | None:
    """Выбрать обладателя наибольшей ставки с разрешением ничьей движком."""
    if candidates is None:
        candidates = [p.id for p in game.players if not p.out]
    valid = []
    for player_id in candidates:
        if (type(player_id) is int
                and 0 <= player_id < len(game.players)
                and not game.players[player_id].out
                and bids.get(player_id, 0) > 0):
            valid.append(player_id)
    if not valid:
        return None
    highest = max(bids[player_id] for player_id in valid)
    tied = {player_id for player_id in valid if bids[player_id] == highest}
    for player_id in auction_bid_order(game):
        if player_id in tied:
            return player_id
    return min(tied)


def _binary_search_max_price(predicate, low: int, high: int) -> int:
    """Максимальное целое ``b`` на ``[low, high]`` с истинным предикатом.

    Предполагается, что увеличение цены не повышает привлекательность
    покупки, поэтому проверяемый предикат образует истинный префикс.
    Монотонность отдельно не проверяется (запрет раздела 6.1 ТЗ).
    """
    if high < low:
        return 0
    best = 0
    left, right = low, high
    while left <= right:
        middle = (left + right) // 2
        if predicate(middle):
            best = middle
            left = middle + 1
        else:
            right = middle - 1
    return best


def _initial_bids(evaluator: _AuctionEvaluator) -> dict[int, int]:
    result: dict[int, int] = {}
    for player_id in evaluator.active_ids:
        capacity = evaluator.capacity(player_id)
        if capacity < MIN_AUCTION_BID:
            result[player_id] = 0
            continue
        baseline = evaluator.free_probability(player_id)

        def better(price: int, pid: int = player_id, base: float = baseline) -> bool:
            probability = evaluator.acquisition_probability(pid, price, pid)
            return probability is not None and probability > base

        result[player_id] = _binary_search_max_price(
            better, MIN_AUCTION_BID, capacity,
        )
    return result


def _refine_bids(
    evaluator: _AuctionEvaluator,
    previous_bids: dict[int, int],
) -> dict[int, int]:
    result: dict[int, int] = {}
    # Все расчёты идут по неизменному снимку previous_bids: ставки внутри
    # одного прохода не обновляются последовательно.
    snapshot = {
        int(player_id): int(previous_bids.get(player_id, 0) or 0)
        for player_id in evaluator.active_ids
    }
    for player_id in evaluator.active_ids:
        others = [
            other for other in evaluator.active_ids if other != player_id
        ]
        capable_others = [
            other for other in others
            if snapshot.get(other, 0) >= MIN_AUCTION_BID
        ]
        if not capable_others:
            # Никто из оставшихся не готов участвовать даже по минимальной
            # цене — лот остаётся свободным.
            baseline = evaluator.free_probability(player_id)
        else:
            winner = resolve_highest_bidder(
                evaluator.game, snapshot, capable_others,
            )
            winner_bid = snapshot[winner]
            rest = [
                other for other in capable_others if other != winner
            ]
            if rest:
                second_max = max(snapshot[other] for other in rest)
                opponent_price = second_max + FORECAST_MARKUP
            else:
                opponent_price = MIN_AUCTION_BID
            # Победитель не может заплатить выше собственной допустимой
            # ставки (а она уже ограничена финансовыми возможностями).
            if opponent_price > winner_bid:
                opponent_price = winner_bid
            baseline = evaluator.acquisition_probability(
                winner, opponent_price, player_id,
            )
            if baseline is None:
                baseline = evaluator.free_probability(player_id)

        capacity = evaluator.capacity(player_id)
        if capacity < MIN_AUCTION_BID:
            result[player_id] = 0
            continue

        def better(price: int, pid: int = player_id, base: float = baseline) -> bool:
            probability = evaluator.acquisition_probability(pid, price, pid)
            return probability is not None and probability > base

        result[player_id] = _binary_search_max_price(
            better, MIN_AUCTION_BID, capacity,
        )
    return result


# ---------------------------------------------------------------------------
# Публичные функции расчёта максимальных ставок
# ---------------------------------------------------------------------------

def initial_max_bids(
    model,
    game: Game,
    lot: int | None = None,
) -> dict[int, int]:
    """Рассчитать начальные максимальные ставки ``B_i^(0)``."""
    lot = resolve_auction_lot(game, lot)
    evaluator = _AuctionEvaluator(model, game, lot)
    return _initial_bids(evaluator)


def refine_max_bids(
    model,
    game: Game,
    previous_bids: dict[int, int],
    lot: int | None = None,
) -> dict[int, int]:
    """Один проход уточнения ставок по предыдущему набору ``B_i``."""
    lot = resolve_auction_lot(game, lot)
    evaluator = _AuctionEvaluator(model, game, lot)
    return _refine_bids(evaluator, previous_bids)


def calculate_bid_rounds(
    model,
    game: Game,
    lot: int | None = None,
) -> AuctionBidRounds:
    """Выполнить все три расчёта: ``B^(0)``, ``B^(1)``, ``B^(2)``."""
    lot = resolve_auction_lot(game, lot)
    evaluator = _AuctionEvaluator(model, game, lot)
    initial = _initial_bids(evaluator)
    first = _refine_bids(evaluator, initial)
    second = _refine_bids(evaluator, first)
    return AuctionBidRounds(
        initial=dict(initial),
        first_refinement=dict(first),
        second_refinement=dict(second),
    )


def calculate_max_bids(
    model,
    game: Game,
    lot: int | None = None,
) -> dict[int, int]:
    """Итоговые максимальные приемлемые ставки ``B_i^(2)``."""
    return calculate_bid_rounds(model, game, lot).final


# ---------------------------------------------------------------------------
# Прогнозирование трёх состояний аукциона
# ---------------------------------------------------------------------------

def _normalized_bids(
    game: Game,
    bids: dict[int, int],
) -> dict[int, int]:
    result: dict[int, int] = {}
    for player in game.players:
        if player.out:
            continue
        value = bids.get(player.id, 0)
        if type(value) is not int or value < 0:
            raise ValueError("Максимальные ставки должны быть целыми >= 0.")
        result[player.id] = value
    return result


def _scenario_for_acquisition(
    evaluator: _AuctionEvaluator,
    *,
    name: str,
    buyer_id: int,
    price: int,
    target_id: int,
) -> AuctionScenario:
    probability = evaluator.acquisition_probability(
        buyer_id, price, target_id,
    )
    if probability is None:
        return AuctionScenario(
            name=name,
            valid=False,
            buyer_id=buyer_id,
            price=price,
            probability=None,
            reason="insufficient_funds",
        )
    return AuctionScenario(
        name=name,
        valid=True,
        buyer_id=buyer_id,
        price=price,
        probability=probability,
    )


def forecast_auction(
    model,
    game: Game,
    bot_id: int | None = None,
    *,
    lot: int | None = None,
    max_bids: dict[int, int] | None = None,
) -> AuctionForecast:
    """Спрогнозировать три состояния и выбрать прямую покупку или аукцион.

    ``max_bids`` — уже рассчитанные итоговые ставки ``B_i^(2)``. Если они не
    переданы, выполняются все три расчёта. В состоянии победы нашего бота
    цена равна максимальной ставке сильнейшего соперника + 5 (или минимальной
    цене аукциона, если соперников нет) и не может превышать собственную
    максимальную ставку. В состоянии победы соперника цена равна второй
    максимальной ставке среди всех участников + 5 (или минимальной цене при
    отсутствии второго участника), ограниченной ставкой победителя.
    """
    lot = resolve_auction_lot(game, lot)
    if bot_id is None:
        bot_id = game.active
    if type(bot_id) is not int or not 0 <= bot_id < len(game.players):
        raise ValueError("Некорректный номер нашего бота.")
    if game.players[bot_id].out:
        raise ValueError("Наш бот выбыл и не участвует в аукционе.")

    evaluator = _AuctionEvaluator(model, game, lot)
    if max_bids is None:
        initial = _initial_bids(evaluator)
        first = _refine_bids(evaluator, initial)
        final_bids = _refine_bids(evaluator, first)
    else:
        final_bids = _normalized_bids(game, max_bids)

    bank_price = BOARD[lot].price
    active_ids = evaluator.active_ids

    direct = _scenario_for_acquisition(
        evaluator,
        name=SCENARIO_DIRECT,
        buyer_id=bot_id,
        price=bank_price,
        target_id=bot_id,
    )

    opponent_ids = [pid for pid in active_ids if pid != bot_id]
    capable_opponents = [
        pid for pid in opponent_ids
        if final_bids.get(pid, 0) >= MIN_AUCTION_BID
    ]

    # Состояние 2: наш бот выигрывает торги.
    if capable_opponents:
        strongest_opponent = resolve_highest_bidder(
            game, final_bids, capable_opponents,
        )
        bot_win_price = (
            final_bids[strongest_opponent] + FORECAST_MARKUP
        )
    else:
        strongest_opponent = None
        bot_win_price = MIN_AUCTION_BID
    own_max = final_bids.get(bot_id, 0)
    if bot_win_price > own_max:
        bot_wins = AuctionScenario(
            name=SCENARIO_BOT_WINS,
            valid=False,
            buyer_id=bot_id,
            price=bot_win_price,
            probability=None,
            reason="price_above_own_max_bid",
        )
    else:
        bot_wins = _scenario_for_acquisition(
            evaluator,
            name=SCENARIO_BOT_WINS,
            buyer_id=bot_id,
            price=bot_win_price,
            target_id=bot_id,
        )

    # Состояние 3: аукцион выигрывает соперник.
    if not capable_opponents:
        opponent_wins = AuctionScenario(
            name=SCENARIO_OPPONENT_WINS,
            valid=False,
            buyer_id=None,
            price=None,
            probability=None,
            reason="no_capable_opponent",
        )
    else:
        winner = resolve_highest_bidder(
            game, final_bids, capable_opponents,
        )
        winner_bid = final_bids[winner]
        capable_all = [
            pid for pid in active_ids
            if final_bids.get(pid, 0) >= MIN_AUCTION_BID
        ]
        if len(capable_all) >= 2:
            ordered_bids = sorted(
                (final_bids[pid] for pid in capable_all), reverse=True,
            )
            opponent_price = ordered_bids[1] + FORECAST_MARKUP
        else:
            opponent_price = MIN_AUCTION_BID
        if opponent_price > winner_bid:
            opponent_price = winner_bid
        opponent_wins = _scenario_for_acquisition(
            evaluator,
            name=SCENARIO_OPPONENT_WINS,
            buyer_id=winner,
            price=opponent_price,
            target_id=bot_id,
        )

    auction_scenarios = [
        scenario for scenario in (bot_wins, opponent_wins)
        if scenario.valid and scenario.probability is not None
    ]
    if direct.valid and direct.probability is not None:
        best_auction = max(
            (scenario.probability for scenario in auction_scenarios),
            default=None,
        )
        # При равенстве вероятностей прямое приобретение рассматривается
        # первым и выбирается как более простое действие.
        if best_auction is None or direct.probability >= best_auction:
            chosen_strategy = SCENARIO_DIRECT
            chosen_action = {"type": "buy"}
        else:
            chosen_strategy = "auction"
            chosen_action = {"type": "auction"}
    else:
        chosen_strategy = "auction"
        chosen_action = {"type": "auction"}

    return AuctionForecast(
        lot=lot,
        bank_price=bank_price,
        bot_id=bot_id,
        max_bids=dict(final_bids),
        direct_purchase=direct,
        bot_wins_auction=bot_wins,
        opponent_wins_auction=opponent_wins,
        chosen_strategy=chosen_strategy,
        chosen_action=chosen_action,
    )


def choose_buy_or_auction(
    model,
    game: Game,
    bot_id: int | None = None,
    *,
    lot: int | None = None,
    max_bids: dict[int, int] | None = None,
) -> dict[str, Any]:
    """Вернуть действие ``buy`` или ``auction`` для свободного лота."""
    return forecast_auction(
        model, game, bot_id, lot=lot, max_bids=max_bids,
    ).chosen_action


# ---------------------------------------------------------------------------
# Фактическое участие в аукционе
# ---------------------------------------------------------------------------

def choose_auction_action(
    game: Game,
    max_bid: int,
    *,
    player_id: int | None = None,
    step: int = AUCTION_BID_STEP,
) -> dict[str, Any]:
    """Фактическое действие бота в фазе аукциона.

    Бот повышает предыдущую названную ставку на 10 (последняя цифра
    сохраняется) и участвует, пока следующая ставка не превышает его
    рассчитанный предел и имеющиеся наличные. Иначе бот пасует. Максимальная
    ставка не раскрывается: называется только очередная допустимая ставка.
    """
    if game.phase != "auction" or game.auction is None:
        raise ValueError("Действие аукциона доступно только в фазе auction.")
    if type(max_bid) is not int or max_bid < 0:
        raise ValueError("max_bid должен быть неотрицательным целым.")
    if type(step) is not int or step <= 0:
        raise ValueError("Шаг ставки должен быть положительным целым.")
    actor = game.actor
    if player_id is not None and actor.id != player_id:
        raise ValueError("Сейчас ходит другой участник аукциона.")
    current = int(game.auction.get("bid", 0))
    next_bid = current + step
    if next_bid <= max_bid and next_bid <= actor.cash:
        return {"type": "bid", "amount": next_bid}
    return {"type": "pass"}


def choose_auction_action_from_model(
    model,
    game: Game,
    *,
    lot: int | None = None,
    rounds: AuctionBidRounds | None = None,
) -> dict[str, Any]:
    """Рассчитать ставки по модели и вернуть очередное действие аукциона."""
    if game.phase != "auction" or game.auction is None:
        raise ValueError("Действие аукциона доступно только в фазе auction.")
    if rounds is None:
        rounds = calculate_bid_rounds(model, game, lot)
    actor = game.actor
    max_bid = rounds.final.get(actor.id, 0)
    return choose_auction_action(game, max_bid, player_id=actor.id)
