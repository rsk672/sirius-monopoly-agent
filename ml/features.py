"""Извлечение входных признаков игровой позиции.

Реализованы все четыре группы признаков (23 значения в порядке
``FEATURE_NAMES``), общие помощники для расчёта аренды, групп и ликвидности,
а также сборка полного вектора признаков игрока.
"""
from __future__ import annotations

from typing import NamedTuple

from engine import BOARD, GROUPS, STATIONS, UTILITIES

FEATURE_SCHEMA_VERSION = 1
FEATURE_COUNT = 23

SIMPLE_FEATURE_NAMES = (
    "cash",
    "mortgage_reserve",
    "full_liquidation_reserve",
    "unmortgaged_count",
    "mortgaged_count",
    "mortgage_redeem_cost",
    "jail_turns_worst_case",
    "turn_order",
)

# Полная схема из ТЗ. Порядок групп и признаков менять нельзя.
FEATURE_NAMES = SIMPLE_FEATURE_NAMES + (
    # Группа 2. Усреднённые характеристики поля.
    "field_expected_current",
    "field_second_worst_current",
    "field_expected_developed_delta",
    "field_second_worst_developed_delta",
    "field_expected_absolute_delta",
    "field_second_worst_absolute_delta",
    # Группа 3. Прогноз денежных изменений.
    "forecast_net_own_turn_1",
    "forecast_net_own_turn_2",
    "forecast_net_own_turn_3",
    # Группа 4. Ближайшие клетки.
    "nearest_free_price_8",
    "nearest_cost_8",
    "nearest_free_price_second_16",
    "nearest_cost_second_16",
    "nearest_free_price_second_24",
    "nearest_cost_second_24",
)
assert len(FEATURE_NAMES) == FEATURE_COUNT
FORECAST_INDICES = tuple(
    i for i, name in enumerate(FEATURE_NAMES) if name.startswith("forecast_net_")
)

PROPERTY_KINDS = frozenset(("lot", "station", "utility"))
PROPERTY_INDICES = tuple(
    i for i, tile in enumerate(BOARD) if tile.kind in PROPERTY_KINDS
)


# ---------------------------------------------------------------------------
# Общие игровые помощники
# ---------------------------------------------------------------------------

def group_complete(owners, owner: int, group: int) -> bool:
    """Принадлежат ли все улицы цветовой группы одному владельцу."""
    if owner < 0 or group < 0:
        return False
    return all(owners[i] == owner for i in GROUPS[group])


def group_has_buildings(levels, group: int) -> bool:
    """Есть ли в цветовой группе хотя бы одна постройка."""
    if group < 0:
        return False
    return any(levels[i] for i in GROUPS[group])


def owned_properties(game, player) -> list[int]:
    """Все объекты недвижимости игрока: улицы, ж/д и коммунальные."""
    return [i for i in PROPERTY_INDICES if game.owners[i] == player.id]


def is_mortgageable_now(game, index: int) -> bool:
    """Можно ли заложить объект прямо сейчас, без продажи построек.

    Правило совпадает с ``Game.bank_options``: объект принадлежит игроку,
    ещё не заложен, имеет залоговую стоимость, а в его цветовой группе нет
    построек. Ж/д и коммунальные не входят в цветовые группы и потому не
    блокируются постройками.
    """
    tile = BOARD[index]
    if tile.kind not in PROPERTY_KINDS:
        return False
    if game.owners[index] < 0 or game.mortgaged[index]:
        return False
    if tile.mortgage <= 0:
        return False
    if tile.kind != "lot":
        return True
    return not group_has_buildings(game.levels, tile.group)


def mortgage_reserve(game, player) -> int:
    """Признак 2: сумма залога доступных сейчас объектов, без кэша."""
    return sum(
        BOARD[i].mortgage
        for i in PROPERTY_INDICES
        if game.owners[i] == player.id and is_mortgageable_now(game, i)
    )


def building_sale_value(game, player) -> int:
    """Сумма от законной продажи всех домов и отелей игрока.

    Движок продаёт каждый уровень постройки за половину стоимости
    строительства. Для отеля (уровень 5) полная ликвидация эквивалентна
    продаже отеля и последующих четырёх домов либо продаже построек района
    через ``sell_group``; итоговая сумма одинакова: ``level * build // 2``.
    """
    return sum(
        game.levels[i] * (BOARD[i].build // 2)
        for i in PROPERTY_INDICES
        if game.owners[i] == player.id
    )


def full_liquidation_reserve(game, player) -> int:
    """Признак 3: дополнительная сумма после продажи построек и залога.

    Учитываются только те объекты, которые нельзя было заложить до продажи
    зданий. Объекты, уже вошедшие в признак 2, повторно не считаются.
    """
    mortgageable_now = {
        i for i in PROPERTY_INDICES
        if game.owners[i] == player.id and is_mortgageable_now(game, i)
    }
    additional_mortgage = sum(
        BOARD[i].mortgage
        for i in PROPERTY_INDICES
        if game.owners[i] == player.id
        and not game.mortgaged[i]
        and i not in mortgageable_now
    )
    return building_sale_value(game, player) + additional_mortgage


def total_reserves(game, player) -> int:
    """Все денежные резервы игрока: кэш + признаки 2 и 3."""
    return player.cash + mortgage_reserve(game, player) + full_liquidation_reserve(game, player)


def mortgage_redeem_cost(game, player) -> int:
    """Признак 6: стоимость выкупа всех заложенных объектов с процентами."""
    return sum(
        BOARD[i].mortgage + BOARD[i].interest
        for i in PROPERTY_INDICES
        if game.owners[i] == player.id and game.mortgaged[i]
    )


def rent_value(index: int, owners, levels, mortgaged, *, dice_sum: int = 7) -> int:
    """Аренда клетки для произвольного состояния поля.

    ``owners``, ``levels`` и ``mortgaged`` могут быть как текущими массивами
    партии, так и гипотетическими. Для коммунальных предприятий сумма
    кубиков задаётся явно; по умолчанию используется среднее 7.
    """
    tile = BOARD[index]
    owner = owners[index]
    if owner < 0 or mortgaged[index]:
        return 0
    if tile.kind == "station":
        count = sum(owners[i] == owner for i in STATIONS)
        if not count:
            return 0
        return (25, 50, 100, 200)[min(count, 4) - 1]
    if tile.kind == "utility":
        count = sum(owners[i] == owner for i in UTILITIES)
        if not count:
            return 0
        return (10 if count == 2 else 4) * dice_sum
    if tile.kind == "lot" and group_complete(owners, owner, tile.group):
        return tile.rents[levels[index]] if levels[index] else 2 * tile.base
    return tile.base


def current_rent(game, index: int, *, dice_sum: int = 7) -> int:
    """Аренда клетки в текущем состоянии партии."""
    return rent_value(index, game.owners, game.levels, game.mortgaged,
                      dice_sum=dice_sum)


# ---------------------------------------------------------------------------
# Группа 1. Простые характеристики (признаки 1–8)
# ---------------------------------------------------------------------------

def simple_features(game, player) -> tuple:
    """Восемь простых признаков одного игрока в порядке ТЗ."""
    owned = owned_properties(game, player)
    unmortgaged = [i for i in owned if not game.mortgaged[i]]
    mortgaged = [i for i in owned if game.mortgaged[i]]
    return (
        player.cash,
        mortgage_reserve(game, player),
        full_liquidation_reserve(game, player),
        len(unmortgaged),
        len(mortgaged),
        mortgage_redeem_cost(game, player),
        int(player.jail),
        (player.id - game.active) % len(game.players),
    )


# ---------------------------------------------------------------------------
# Группа 2. Усреднённые характеристики поля (признаки 9–14)
# ---------------------------------------------------------------------------

class FieldState(NamedTuple):
    """Состояние поля для расчёта гипотетической аренды."""

    owners: tuple[int, ...]
    levels: tuple[int, ...]
    mortgaged: tuple[bool, ...]


def current_field(game) -> FieldState:
    """Фактическое текущее состояние поля."""
    return FieldState(tuple(game.owners), tuple(game.levels),
                      tuple(game.mortgaged))


def _develop_full_groups(owners, levels, mortgaged) -> FieldState:
    """Выкупить залоги и построить отели во всех полных цветовых группах."""
    owners = list(owners)
    levels = list(levels)
    mortgaged = list(mortgaged)
    for indices in GROUPS.values():
        owner = owners[indices[0]]
        if owner >= 0 and all(owners[i] == owner for i in indices):
            for i in indices:
                levels[i] = 5
                mortgaged[i] = False
    return FieldState(tuple(owners), tuple(levels), tuple(mortgaged))


def developed_field(game) -> FieldState:
    """Развитое поле: владельцы те же, полные группы застроены отелями."""
    return _develop_full_groups(game.owners, game.levels, game.mortgaged)


def absolute_developed_field(game) -> FieldState:
    """Абсолютно развитое поле.

    Сначала свободная последняя улица передаётся игроку, который уже владеет
    всеми остальными улицами группы. Если свободных улиц больше одной или
    остальные принадлежат разным игрокам, группа остаётся неполной. Затем
    полные группы выкупаются из залога и застраиваются отелями.
    """
    owners = list(game.owners)
    levels = list(game.levels)
    mortgaged = list(game.mortgaged)
    for indices in GROUPS.values():
        free = [i for i in indices if owners[i] < 0]
        if len(free) != 1:
            continue
        other_owners = {owners[i] for i in indices if owners[i] >= 0}
        if len(other_owners) != 1:
            continue
        owner = next(iter(other_owners))
        lot = free[0]
        owners[lot] = owner
        levels[lot] = 0
        mortgaged[lot] = False
    return _develop_full_groups(owners, levels, mortgaged)


def active_players(game) -> list:
    """Игроки, которые ещё участвуют в партии."""
    return [player for player in game.players if not player.out]


def field_delta_values(game, player, field: FieldState | None = None) -> tuple[float, ...]:
    """Значения ``Delta_i(s)`` для всех 40 клеток поля.

    ``Income_i`` — ожидаемая входящая аренда за один круг: каждый из
    ``n-1`` соперников один раз попадает на случайную клетку. ``Expense_i(s)``
    — аренда или налог при попадании самого игрока на клетку ``s``.
    """
    if field is None:
        field = current_field(game)
    n = len(active_players(game))
    rents = [
        rent_value(i, field.owners, field.levels, field.mortgaged, dice_sum=7)
        for i in range(len(BOARD))
    ]
    income = ((n - 1) / len(BOARD)
              * sum(rents[i] for i in range(len(BOARD))
                    if field.owners[i] == player.id))
    deltas = []
    for i in range(len(BOARD)):
        owner = field.owners[i]
        if owner == player.id:
            expense = 0
        elif owner >= 0:
            expense = rents[i]
        elif BOARD[i].kind == "tax":
            expense = BOARD[i].price
        else:
            expense = 0
        deltas.append(income - expense)
    return tuple(deltas)


def field_metrics(game, player, field: FieldState | None = None) -> tuple[float, float]:
    """Математическое ожидание и второй худший результат ``Delta_i``."""
    deltas = field_delta_values(game, player, field)
    expected = sum(deltas) / len(deltas)
    second_worst = sorted(deltas)[1]
    return expected, second_worst


def field_features(game, player) -> tuple:
    """Шесть признаков группы 2 в порядке ТЗ."""
    current = field_metrics(game, player, current_field(game))
    developed = field_metrics(game, player, developed_field(game))
    absolute = field_metrics(game, player, absolute_developed_field(game))
    return (
        current[0],
        current[1],
        developed[0] - current[0],
        developed[1] - current[1],
        absolute[0] - developed[0],
        absolute[1] - developed[1],
    )


# ---------------------------------------------------------------------------
# Группа 4. Ближайшие клетки (признаки 18–23)
# ---------------------------------------------------------------------------

NEAREST_WINDOWS = (8, 16, 24)
NEAREST_UTILITY_DICE_SUM = 11


def following_tiles(pos: int, count: int) -> tuple[int, ...]:
    """Следующие ``count`` клеток по направлению движения без текущей."""
    pos %= len(BOARD)
    return tuple((pos + step) % len(BOARD) for step in range(1, count + 1))


def free_property_price(game, index: int) -> int:
    """Цена свободного объекта недвижимости; 0, если клетка не свободна."""
    tile = BOARD[index]
    if tile.kind not in PROPERTY_KINDS or game.owners[index] >= 0:
        return 0
    return tile.price


def mandatory_landing_cost(game, player, index: int) -> int:
    """Обязательный расход игрока при попадании на клетку.

    Учитываются аренда чужого объекта и налоги. Свободные и собственные
    объекты, заложенное имущество, «Шанс» и «Общественная казна» расходов
    при попадании не дают. Для коммунальных предприятий используется сумма
    броска 11.
    """
    tile = BOARD[index]
    if tile.kind == "tax":
        return tile.price
    if tile.kind not in PROPERTY_KINDS:
        return 0
    owner = game.owners[index]
    if owner < 0 or owner == player.id:
        return 0
    return rent_value(
        index, game.owners, game.levels, game.mortgaged,
        dice_sum=NEAREST_UTILITY_DICE_SUM,
    )


def _ranked_value(values: list[int], rank: int) -> int:
    """``rank``-е по величине значение; одинаковые значения не схлопываются."""
    if len(values) < rank:
        return 0
    return sorted(values, reverse=True)[rank - 1]


def nearest_features(game, player) -> tuple:
    """Шесть признаков группы 4 в порядке ТЗ.

    Для окон из 8, 16 и 24 следующих клеток берутся самая дорогая свободная
    недвижимость / наибольший обязательный расход, а затем вторые по величине
    значения среди свободных объектов и расходов соответственно. При
    недостатке значений возвращается 0.
    """
    pos = player.pos % len(BOARD)
    result = []
    for window in NEAREST_WINDOWS:
        free_prices = []
        costs = []
        for index in following_tiles(pos, window):
            price = free_property_price(game, index)
            if price:
                free_prices.append(price)
            cost = mandatory_landing_cost(game, player, index)
            if cost:
                costs.append(cost)
        rank = 1 if window == 8 else 2
        result.append(_ranked_value(free_prices, rank))
        result.append(_ranked_value(costs, rank))
    return tuple(result)


def feature_vector(game, player, *, with_forecast: bool = True) -> tuple:
    """Все 23 признака игрока в порядке ``FEATURE_NAMES``."""
    # Локальный импорт разрывает цикл features <-> forecast.
    from ml.forecast import forecast_features

    return (
        simple_features(game, player)
        + field_features(game, player)
        + (forecast_features(game, player) if with_forecast else (0.0,) * len(FORECAST_INDICES))
        + nearest_features(game, player)
    )
