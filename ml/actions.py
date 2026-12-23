"""Одношаговое оценивание действий и финансовые решения ML-бота.

Модуль реализует этап 8 ТЗ поверх существующего движка без изменения его
правил:

* перечисление конкретных законных действий игрока (с отдельными лотами для
  застройки, продажи построек, залога и выкупа);
* оценку действия через копию партии: после действия заново считаются все 23
  признака каждого активного игрока и вероятности победы по Softmax-модели;
* усреднение вероятностей победы для случайных действий (бросок кубиков и
  последующие карточки/броски коммунальных предприятий) по вероятностям
  исходов, а не усреднение признаков;
* жадный выбор законных операций получения денег (продажа зданий, продажа
  построек района, залог) по максимуму предсказанной вероятности победы.

Допущение промежуточной версии из ТЗ: при моделировании потенциального
действия денежный баланс может стать отрицательным, но модуль отрицательного
баланса не должен превышать сумму первых трёх признаков игрока до действия.
Реальные операции получения денег всегда выполняются через обычные правила
``Game.apply`` и ``Game.bank_options``.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import sys
from typing import Any, Iterable

from engine import BOARD, Game
from ml.features import FORECAST_INDICES, active_players, feature_vector, simple_features
from ml.snapshot import copy_game

BANK_KINDS = ("mortgage", "redeem", "sell_building", "sell_group")
MONEY_RAISING_KINDS = ("sell_building", "sell_group", "mortgage")
COST_KINDS = frozenset(("buy", "build", "redeem", "bail"))


class CannotRaiseFundsError(ValueError):
    """Не удалось законными операциями получить необходимую сумму."""


@dataclass(frozen=True)
class ActionScore:
    """Оценка одного действия: само действие и вероятность победы бота."""

    action: dict[str, Any]
    probability: float


# ---------------------------------------------------------------------------
# Оценка состояния и действий
# ---------------------------------------------------------------------------

def win_probability(model, game: Game, player_id: int) -> float:
    """Вероятность победы игрока по всем активным участникам партии.

    При переборе цены повторно используем признаки поля. Выбывший игрок
    имеет вероятность 0; если в партии остался один активный игрок, Softmax
    возвращает для него 1.
    """
    # Бросок может завершить партию, в том числе по лимиту раундов.
    # Известный результат важнее прогноза. Ничья делит очко.
    if game.phase == "end" and game.winner_ids:
        return 1.0 / len(game.winner_ids) if player_id in game.winner_ids else 0.0
    active = active_players(game)
    if not active:
        return 0.0
    target_index = None
    for index, player in enumerate(active):
        if player.id == player_id:
            target_index = index
            break
    if target_index is None:
        return 0.0
    # Пропускаем расчёт только у модели, обученной без прогнозов.
    skip_forecast = (
        getattr(model, "metadata", {}).get("model_version") == "four_players_20"
        and all(model.weights[i] == 0 for i in FORECAST_INDICES)
    )

    def features(player):
        if skip_forecast:
            return feature_vector(game, player, with_forecast=False)
        return feature_vector(game, player)

    cache = getattr(game, "_ml_cache", None)
    if cache is None:
        vectors = [features(player) for player in active]
    else:
        # Из 23 признаков только первый зависит от суммы денег.
        key = ("vectors", skip_forecast, tuple(game.owners), tuple(game.levels), tuple(game.mortgaged),
               game.active, game.phase, game.doubles,
               tuple((p.id, p.pos, p.jail) for p in active))
        if key not in cache:
            cache[key] = [features(p)[1:] for p in active]
        vectors = [(p.cash,) + tail for p, tail in zip(active, cache[key])]
    probabilities = model.probabilities(vectors)
    if len(probabilities) != len(active):
        raise ValueError("Модель вернула неверное число вероятностей.")
    probability = float(probabilities[target_index])
    if not math.isfinite(probability) or probability < 0.0:
        raise ValueError("Модель вернула некорректную вероятность победы.")
    return probability


def required_cash(game: Game, action: dict[str, Any]) -> int:
    """Сколько наличных требует действие игрока в текущем состоянии.

    Для операций, дающих деньги (залог, продажа построек), и для действий
    без немедленной оплаты возвращается 0. Для сделки ``accept`` оплата
    учитывается только у покупателя.
    """
    if not isinstance(action, dict):
        raise ValueError("Действие должно быть словарём.")
    kind = action.get("type")
    player = game.actor
    if kind == "buy":
        return BOARD[player.pos].price
    if kind == "build":
        lot = action.get("lot")
        if type(lot) is not int or not 0 <= lot < len(BOARD):
            raise ValueError("Некорректный номер участка для строительства.")
        return BOARD[lot].build
    if kind == "redeem":
        lot = action.get("lot")
        if type(lot) is not int or not 0 <= lot < len(BOARD):
            raise ValueError("Некорректный номер объекта для выкупа.")
        return BOARD[lot].mortgage + BOARD[lot].interest
    if kind == "bail":
        return 50
    if kind == "bid":
        amount = action.get("amount", 0)
        if type(amount) is not int or amount < 0:
            raise ValueError("Некорректная сумма ставки.")
        return amount
    if kind == "accept" and game.trade is not None:
        if player.id == game.trade.get("from"):
            price = game.trade.get("price", 0)
            return price if type(price) is int and price > 0 else 0
        return 0
    return 0


def negative_balance_limit(game: Game, player) -> int:
    """Сумма первых трёх признаков игрока до совершения действия.

    Именно эта величина ограничивает модуль отрицательного баланса при
    моделировании потенциального действия (допущение раздела 5.6 ТЗ).
    """
    first_three = simple_features(game, player)[:3]
    return sum(first_three)


def simulate_action(
    game: Game,
    action: dict[str, Any],
    *,
    allow_negative_balance: bool = True,
) -> Game:
    """Вернуть независимую копию партии после применения действия.

    Оригинальная партия не изменяется. Если действию не хватает наличных,
    при ``allow_negative_balance=True`` оно моделируется с временно
    увеличенным балансом, а после применения разница списывается обратно,
    образуя отрицательный баланс. Его модуль проверяется по сумме первых
    трёх признаков игрока до действия. Сами правила движка при этом не
    подменяются: действие всё равно проверяется ``Game.apply``.
    """
    if not isinstance(action, dict) or "type" not in action:
        raise ValueError("Действие должно быть словарём с полем type.")
    clone = copy_game(game)
    player_id = game.actor.id
    cost = required_cash(game, action)
    deficit = 0
    if action["type"] in COST_KINDS and cost > clone.actor.cash:
        deficit = cost - clone.actor.cash
        if not allow_negative_balance:
            raise ValueError("Недостаточно наличных для действия.")
        limit = negative_balance_limit(game, game.actor)
        if deficit > limit:
            raise ValueError(
                "Отрицательный баланс превышает сумму первых трёх признаков."
            )
        clone.actor.cash += deficit
    if not clone.apply(action):
        raise ValueError(f"Действие недопустимо в текущей позиции: {action!r}.")
    if deficit:
        clone.players[player_id].cash -= deficit
    return clone


def _random_domain(stream: str, caller_frame) -> int:
    """Число равновероятных ветвей одного обращения к ``Game.random``."""
    if stream == "dice":
        return 6
    if stream == "event":
        pool = caller_frame.f_locals.get("pool") if caller_frame else None
        if not pool:
            raise RuntimeError(
                "Не удалось определить колоду для случайного события."
            )
        return len(pool)
    raise ValueError(f"Неизвестный поток случайности: {stream!r}.")


def _evaluate_roll_action(
    model,
    game: Game,
    action: dict[str, Any],
    player_id: int,
) -> float:
    """Точное усреднение вероятности победы по исходам броска.

    Ветвление выполняется по каждому обращению движка к потоку ``dice``
    (6 равновероятных значений) и ``event`` (равновероятные позиции пула
    карточек с учётом весов). Для каждой полной ветви создаётся независимая
    копия, применяется действие, а затем считаются признаки всех игроков.
    """
    if "roll" not in game.actions():
        raise ValueError("Бросок кубиков сейчас недоступен.")

    def explore(path: tuple[int, ...]) -> float:
        clone = copy_game(game)
        calls: list[tuple[str, int]] = []

        def scripted_random(stream: str) -> float:
            index = len(calls)
            caller = sys._getframe(1)
            domain = _random_domain(stream, caller)
            token = path[index] if index < len(path) else 0
            calls.append((stream, domain))
            return (token + 0.5) / domain

        clone.random = scripted_random
        if not clone.apply(action):
            raise ValueError(f"Действие недопустимо в текущей позиции: {action!r}.")
        if len(calls) < len(path):
            raise RuntimeError("Случайный исход оборвался раньше выбранного пути.")
        if len(calls) > len(path):
            domain = calls[len(path)][1]
            total = 0.0
            for token in range(domain):
                total += explore(path + (token,))
            return total / domain
        return win_probability(model, clone, player_id)

    # Первые два обращения — два кубика. Для правил и признаков важны
    # сумма и дубль. Например, 1+5 и 2+4 эквивалентны, а 3+3 — нет.
    # Считаем 15 разных веток, сохраняя кратность и порядок всех 36 пар.
    scores = {}
    total = 0.0
    for first in range(6):
        subtotal = 0.0
        for second in range(6):
            key = (first + second, first == second)
            if key not in scores:
                scores[key] = explore((first, second))
            subtotal += scores[key]
        total += subtotal / 6
    return total / 6


def evaluate_action(
    model,
    game: Game,
    action: dict[str, Any],
    *,
    player_id: int | None = None,
    allow_negative_balance: bool = True,
) -> float:
    """Оценить одно действие вероятностью победы бота.

    Для детерминированных действий копия партии меняется один раз. Для
    ``roll`` перебираются все исходы броска и карточек и усредняются именно
    вероятности победы, а не векторы признаков.
    """
    if not isinstance(action, dict) or "type" not in action:
        raise ValueError("Действие должно быть словарём с полем type.")
    target = game.actor.id if player_id is None else player_id
    if action["type"] == "roll":
        return _evaluate_roll_action(model, game, action, target)
    clone = simulate_action(
        game, action, allow_negative_balance=allow_negative_balance,
    )
    return win_probability(model, clone, target)


def expand_action_choices(game: Game) -> list[dict[str, Any]]:
    """Развернуть доступные движку действия в конкретные действия с лотами.

    Списки ``build``, ``mortgage``, ``redeem``, ``sell_building`` и
    ``sell_group`` разворачиваются в отдельные действия для каждого лота.
    Собственные предложения сделок и встречные цены не рассматриваются
    (раздел 5.7 ТЗ). Карта освобождения из тюрьмы используется только как
    действие ``release`` в тюрьме и сравнивается там с броском на дубль.
    """
    raw = game.actions()
    if not raw:
        return []
    player = game.actor
    bank = game.bank_options()
    result: list[dict[str, Any]] = []
    for choice in raw:
        if choice in BANK_KINDS:
            for lot in bank.get(choice, {}):
                result.append({"type": choice, "lot": lot})
        elif choice == "build":
            for lot in game.developable(player):
                result.append({"type": "build", "lot": lot})
        elif choice == "bid":
            current = game.auction["bid"] if game.auction else 0
            amount = current + 10
            if amount <= player.cash:
                result.append({"type": "bid", "amount": amount})
        elif choice in ("roll", "buy", "auction", "keep_mortgage",
                        "accept", "reject", "pass", "bail", "release"):
            result.append({"type": choice})
        # offer, sell и counter намеренно не разворачиваются: собственные
        # предложения сделок и встречные цены не входят в этап.
    return result


def available_actions(game: Game) -> list[dict[str, Any]]:
    """Законные конкретные действия игрока в текущей позиции."""
    return expand_action_choices(game)


def evaluate_actions(
    model,
    game: Game,
    actions: Iterable[dict[str, Any]] | None = None,
    *,
    player_id: int | None = None,
    allow_negative_balance: bool = True,
) -> list[ActionScore]:
    """Оценить перечень действий, сохранив порядок перебора."""
    if actions is None:
        actions = available_actions(game)
    target = game.actor.id if player_id is None else player_id
    result = []
    for action in actions:
        probability = evaluate_action(
            model, game, action, player_id=target,
            allow_negative_balance=allow_negative_balance,
        )
        result.append(ActionScore(dict(action), probability))
    return result


def choose_best_action(
    model,
    game: Game,
    actions: Iterable[dict[str, Any]] | None = None,
    *,
    player_id: int | None = None,
    allow_negative_balance: bool = True,
) -> dict[str, Any]:
    """Выбрать действие с максимальной предсказанной вероятностью победы.

    При равных вероятностях выбирается первое действие в порядке перебора,
    что делает решение детерминированным.
    """
    scored = evaluate_actions(
        model, game, actions, player_id=player_id,
        allow_negative_balance=allow_negative_balance,
    )
    if not scored:
        raise ValueError("В текущей позиции нет доступных действий.")
    best = scored[0]
    for item in scored[1:]:
        if item.probability > best.probability:
            best = item
    return dict(best.action)


# ---------------------------------------------------------------------------
# Получение необходимых денег: продажа построек и залог
# ---------------------------------------------------------------------------

def money_raising_actions(game: Game) -> list[dict[str, Any]]:
    """Все законные операции получения денег для текущего игрока.

    Используются только правила движка ``Game.bank_options``: продажа одного
    дома/отеля, продажа всех построек района (когда отель нельзя разменять)
    и залог объекта. Отдельные эвристики ценности объектов не применяются.
    """
    options = game.bank_options()
    result: list[dict[str, Any]] = []
    for kind in MONEY_RAISING_KINDS:
        for lot, amount in options.get(kind, {}).items():
            if amount > 0:
                result.append({"type": kind, "lot": lot})
    return result


def choose_funding_action(
    model,
    game: Game,
    needed_cash: int,
    *,
    allow_negative_balance: bool = False,
) -> dict[str, Any] | None:
    """Выбрать одну операцию получения денег по максимуму вероятности победы.

    ``needed_cash`` — целевой уровень наличных. Если наличных уже достаточно,
    возвращается ``None``. Это гарантирует, что залог не будет добровольным:
    операция выбирается только при непосредственной нехватке средств.
    """
    if type(needed_cash) is not int or needed_cash < 0:
        raise ValueError("needed_cash должен быть неотрицательным целым.")
    player = game.actor
    if player.cash >= needed_cash:
        return None
    operations = money_raising_actions(game)
    if not operations:
        raise CannotRaiseFundsError(
            "Нет законных операций для получения необходимых средств."
        )
    scored = evaluate_actions(
        model, game, operations, player_id=player.id,
        allow_negative_balance=allow_negative_balance,
    )
    best = scored[0]
    for item in scored[1:]:
        if item.probability > best.probability:
            best = item
    return dict(best.action)


def plan_funding(
    model,
    game: Game,
    needed_cash: int,
    *,
    max_steps: int | None = None,
    excluded_lots: Iterable[int] = (),
) -> list[dict[str, Any]]:
    """Жадная последовательность законных операций получения денег.

    Планирование идёт на копии партии и не мутирует исходную позицию. На
    каждом шаге среди всех доступных продаж зданий/построек района и залогов
    выбирается операция с максимальной вероятностью победы бота на
    получившейся позиции. Шаги повторяются, пока наличных не станет не
    меньше ``needed_cash`` (в фазе долга — пока долг не будет оплачен).

    ``excluded_lots`` позволяет не трогать указанные объекты (например,
    цветовую группу, в которой планируется строительство, чтобы получение
    денег не сделало выбранное действие невозможным).

    Возвращается список действий в порядке выполнения. Если средств законно
    получить нельзя, возбуждается ``CannotRaiseFundsError``.
    """
    if type(needed_cash) is not int or needed_cash < 0:
        raise ValueError("needed_cash должен быть неотрицательным целым.")
    if max_steps is not None and (
        type(max_steps) is not int or max_steps < 0
    ):
        raise ValueError("max_steps должен быть неотрицательным целым.")
    excluded = set()
    for lot in excluded_lots:
        if type(lot) is not int or not 0 <= lot < len(BOARD):
            raise ValueError("Некорректный номер исключённого объекта.")
        excluded.add(lot)
    target_id = game.actor.id
    clone = copy_game(game)
    initial_phase = clone.phase
    target = clone.players[target_id]

    def goal_reached() -> bool:
        if initial_phase == "debt":
            # В фазе долга движок сам списывает долг в конце операции и
            # передаёт ход; достаточно, чтобы исходный долг был закрыт.
            return (clone.phase != "debt"
                    or clone.actor.id != target_id
                    or not clone.debts)
        return clone.players[target_id].cash >= needed_cash

    if goal_reached() or (initial_phase != "debt" and target.cash >= needed_cash):
        return []
    steps: list[dict[str, Any]] = []
    limit = max_steps if max_steps is not None else 1000
    while not goal_reached():
        if len(steps) >= limit:
            raise CannotRaiseFundsError(
                "Превышен лимит шагов получения необходимых средств."
            )
        operations = [
            action for action in money_raising_actions(clone)
            if action.get("lot") not in excluded
        ]
        if not operations:
            raise CannotRaiseFundsError(
                "Недостаточно законных средств для получения нужной суммы."
            )
        before_cash = clone.players[target_id].cash
        scored = evaluate_actions(
            model, clone, operations, player_id=target_id,
            allow_negative_balance=False,
        )
        best = scored[0]
        for item in scored[1:]:
            if item.probability > best.probability:
                best = item
        action = dict(best.action)
        if not clone.apply(action):
            raise RuntimeError(
                f"Законная операция получения денег отклонена движком: {action!r}."
            )
        if (initial_phase != "debt"
                and clone.players[target_id].cash <= before_cash):
            raise RuntimeError("Операция не увеличила наличные игрока.")
        steps.append(action)
    return steps
