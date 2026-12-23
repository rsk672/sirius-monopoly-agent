"""Прогноз денежных изменений на 1–3 собственных хода (группа 3).

Марковская динамика ведётся по маргинальным распределениям
``(position, jail_attempts)`` каждого игрока. Свойства поля, владельцы,
здания и залоги на протяжении прогноза считаются неизменными.

Для ускорения расчёт разделён на два уровня:

* ``movement_profile`` — кэшируемый переход только по движению для состояния
  ``(position, jail_attempts, start_doubles)``. Он не зависит от владельцев,
  зданий, залогов и наличных и содержит распределение конечных состояний,
  ожидаемые посещения клеток по видам аренды, число проходов «Вперёд» и
  ожидаемое число вытягиваний карт;
* ``turn_outcomes`` — линейный по профилю расчёт денежных изменений с учётом
  текущего состояния поля и игроков.

Моделируются обычные броски, дубли и три дубля подряд, тюрьма, «Шанс» и
«Общественная казна» с возвращением карт, аренда, налоги, прохождение
«Вперёд» и непосредственные денежные эффекты карточек.
"""
from __future__ import annotations

from collections import defaultdict
from functools import lru_cache
from typing import NamedTuple

from engine import BOARD, CHANCE_CARDS, CHEST_CARDS, STATIONS, UTILITIES
from ml.features import active_players, rent_value

DICE_OUTCOMES = 36
BOARD_SIZE = len(BOARD)
PROPERTY_KINDS = frozenset(("lot", "station", "utility"))
MAX_CARD_DEPTH = 8
UTILITY_CARD_RENT = 10 * 7


def _make_card_pool(deck):
    total = sum(card.get("weight", 1) for card in deck)
    return tuple((card, card.get("weight", 1) / total) for card in deck)


# Колода всегда считается полной. Карты освобождения из тюрьмы не хранятся
# и не учитываются, поэтому их вытягивание даёт пустой исход.
CHANCE_POOL = _make_card_pool(CHANCE_CARDS)
CHEST_POOL = _make_card_pool(CHEST_CARDS)


class MovementProfile(NamedTuple):
    """Кэшированный переход одного хода, не зависящий от поля и денег."""

    end_distribution: tuple[tuple[tuple[int, int], float], ...]
    normal_visits: tuple[float, ...]
    station_card_visits: tuple[float, ...]
    utility_card_visits: tuple[float, ...]
    chance_draws: float
    chest_draws: float
    go_passes: float
    jail_payments: float


class _Metrics(NamedTuple):
    """Условные счётчики вдоль одного пути перемещения."""

    normal: dict[int, int]
    station: dict[int, int]
    utility: dict[int, int]
    chance_draws: int = 0
    chest_draws: int = 0
    go_passes: int = 0
    jail_payments: int = 0


class _ProfileOutcome(NamedTuple):
    pos: int
    jail: int
    jailed: bool
    probability: float
    metrics: _Metrics


def _empty_metrics() -> _Metrics:
    return _Metrics({}, {}, {}, 0, 0, 0, 0)


def _merge_counts(first: dict[int, int], second: dict[int, int]) -> dict[int, int]:
    if not second:
        return first
    result = dict(first)
    for tile, count in second.items():
        result[tile] = result.get(tile, 0) + count
    return result


def _merge_metrics(first: _Metrics, second: _Metrics, *,
                   go_delta: int = 0) -> _Metrics:
    return _Metrics(
        _merge_counts(first.normal, second.normal),
        _merge_counts(first.station, second.station),
        _merge_counts(first.utility, second.utility),
        first.chance_draws + second.chance_draws,
        first.chest_draws + second.chest_draws,
        first.go_passes + second.go_passes + go_delta,
        first.jail_payments + second.jail_payments,
    )


def _with_draw(metrics: _Metrics, kind: str) -> _Metrics:
    if kind == "chance":
        return _Metrics(metrics.normal, metrics.station, metrics.utility,
                        metrics.chance_draws + 1, metrics.chest_draws,
                        metrics.go_passes, metrics.jail_payments)
    return _Metrics(metrics.normal, metrics.station, metrics.utility,
                    metrics.chance_draws, metrics.chest_draws + 1,
                    metrics.go_passes, metrics.jail_payments)


def _visit_metrics(pos: int, visit_kind: str) -> _Metrics:
    tile = BOARD[pos]
    if visit_kind == "station" and tile.kind == "station":
        return _Metrics({}, {pos: 1}, {}, 0, 0, 0, 0)
    if visit_kind == "utility" and tile.kind == "utility":
        return _Metrics({}, {}, {pos: 1}, 0, 0, 0, 0)
    return _Metrics({pos: 1}, {}, {}, 0, 0, 0, 0)


def _nearest_stop(pos: int, stops) -> int:
    return next((i for i in stops if i > pos), stops[0])


@lru_cache(maxsize=None)
def _resolve_profile(pos: int, visit_kind: str = "normal",
                     depth: int = 0) -> tuple[_ProfileOutcome, ...]:
    """Разрешить попадание на клетку без расчёта денег.

    ``visit_kind`` равен ``"station"`` или ``"utility"`` только для карточек
    «Ближайшая ж/д» / «Ближайшая коммуналка». Остальные попадания, включая
    перемещения обычными карточками, имеют вид ``"normal"``.
    """
    pos %= BOARD_SIZE
    tile = BOARD[pos]
    base = _visit_metrics(pos, visit_kind)

    if tile.kind == "go_to_jail":
        return (_ProfileOutcome(10, 3, True, 1.0, base),)

    if tile.kind in ("chance", "chest"):
        if depth > MAX_CARD_DEPTH:
            return (_ProfileOutcome(pos, 0, False, 1.0, base),)
        kind = "chance" if tile.kind == "chance" else "chest"
        pool = CHANCE_POOL if kind == "chance" else CHEST_POOL
        base = _with_draw(base, kind)
        outcomes = []
        for card, card_probability in pool:
            for child in _resolve_card_profile(pos, card, depth):
                outcomes.append(_ProfileOutcome(
                    child.pos, child.jail, child.jailed,
                    card_probability * child.probability,
                    _merge_metrics(base, child.metrics),
                ))
        return tuple(outcomes)

    return (_ProfileOutcome(pos, 0, False, 1.0, base),)


def _resolve_card_profile(pos: int, card, depth: int) -> tuple[_ProfileOutcome, ...]:
    """Разрешить эффект одной карточки без денежных изменений."""
    if card.get("jail"):
        return (_ProfileOutcome(10, 3, True, 1.0, _empty_metrics()),)

    if (card.get("token") or "each" in card or "repair" in card
            or "gain" in card):
        # Денежные эффекты этих карт считаются отдельно по числу вытягиваний.
        # Карты освобождения из тюрьмы не хранятся.
        return (_ProfileOutcome(pos, 0, False, 1.0, _empty_metrics()),)

    if card.get("back"):
        target = pos - 3
        go_passes = 0
        visit_kind = "normal"
    elif "move" in card:
        target = card["move"]
        go_passes = 1 if target < pos else 0
        visit_kind = "normal"
    else:
        stops = STATIONS if card.get("station") else UTILITIES
        target = _nearest_stop(pos, stops)
        go_passes = 1 if target < pos else 0
        visit_kind = "station" if card.get("station") else "utility"

    children = _resolve_profile(target, visit_kind, depth + 1)
    return tuple(
        _ProfileOutcome(
            child.pos, child.jail, child.jailed, child.probability,
            _merge_metrics(child.metrics, _empty_metrics(),
                           go_delta=go_passes),
        )
        for child in children
    )


def _accumulate_result(probability: float, metrics: _Metrics,
                       normal: list[float], station: list[float],
                       utility: list[float], draws: list[float]) -> None:
    if not probability:
        return
    for tile, count in metrics.normal.items():
        normal[tile] += probability * count
    for tile, count in metrics.station.items():
        station[tile] += probability * count
    for tile, count in metrics.utility.items():
        utility[tile] += probability * count
    draws[0] += probability * metrics.chance_draws
    draws[1] += probability * metrics.chest_draws
    draws[2] += probability * metrics.go_passes
    draws[3] += probability * metrics.jail_payments


@lru_cache(maxsize=None)
def movement_profile(start_pos: int, start_jail: int,
                     start_doubles: int = 0) -> MovementProfile:
    """Построить и закэшировать профиль одного хода.

    Профиль зависит только от начального состояния ``(position, jail_attempts,
    число уже выпавших подряд дублей)`` и не зависит от денег и владения.
    """
    start_pos %= BOARD_SIZE
    if not 0 <= start_jail <= 3:
        raise ValueError("jail_attempts должен быть от 0 до 3.")
    if not 0 <= start_doubles <= 2:
        raise ValueError("start_doubles должен быть от 0 до 2.")

    end_distribution = defaultdict(float)
    normal = [0.0] * BOARD_SIZE
    station = [0.0] * BOARD_SIZE
    utility = [0.0] * BOARD_SIZE
    draws = [0.0, 0.0, 0.0, 0.0]  # chance, chest, go_passes, jail_payments
    stack = [(start_pos, start_jail, start_doubles, 1.0, _empty_metrics())]

    while stack:
        pos, jail, doubles, probability, path = stack.pop()
        for first in range(1, 7):
            for second in range(1, 7):
                p = probability / DICE_OUTCOMES
                distance = first + second
                is_double = first == second
                go_passes = 1 if pos + distance >= BOARD_SIZE else 0
                landing = (pos + distance) % BOARD_SIZE

                if jail > 0:
                    if is_double:
                        # Освобождение по дублю: движение без доп. броска.
                        for outcome in _resolve_profile(landing, "normal", 0):
                            q = p * outcome.probability
                            final = _merge_metrics(path, outcome.metrics,
                                                   go_delta=go_passes)
                            end_distribution[(outcome.pos, outcome.jail)] += q
                            _accumulate_result(q, final, normal, station,
                                               utility, draws)
                    elif jail > 1:
                        end_distribution[(pos, jail - 1)] += p
                        _accumulate_result(p, path, normal, station,
                                           utility, draws)
                    else:
                        # Третья неудача: штраф и обычное перемещение.
                        for outcome in _resolve_profile(landing, "normal", 0):
                            q = p * outcome.probability
                            final = _merge_metrics(path, outcome.metrics,
                                                   go_delta=go_passes)
                            final = final._replace(
                                jail_payments=final.jail_payments + 1)
                            end_distribution[(outcome.pos, outcome.jail)] += q
                            _accumulate_result(q, final, normal, station,
                                               utility, draws)
                    continue

                next_doubles = doubles + 1
                if is_double and next_doubles == 3:
                    # Три дубля подряд: в тюрьму без перемещения.
                    end_distribution[(10, 3)] += p
                    _accumulate_result(p, path, normal, station, utility,
                                       draws)
                    continue

                for outcome in _resolve_profile(landing, "normal", 0):
                    q = p * outcome.probability
                    final = _merge_metrics(path, outcome.metrics,
                                           go_delta=go_passes)
                    if outcome.jailed:
                        end_distribution[(outcome.pos, outcome.jail)] += q
                        _accumulate_result(q, final, normal, station, utility,
                                           draws)
                    elif is_double:
                        # Промежуточное попадание учитывается, ход продолжается.
                        stack.append((outcome.pos, outcome.jail, next_doubles,
                                      q, final))
                    else:
                        end_distribution[(outcome.pos, outcome.jail)] += q
                        _accumulate_result(q, final, normal, station, utility,
                                           draws)

    return MovementProfile(
        tuple(end_distribution.items()),
        tuple(normal),
        tuple(station),
        tuple(utility),
        draws[0],
        draws[1],
        draws[2],
        draws[3],
    )


def _zero_cash(game) -> list[float]:
    return [0.0] * len(game.players)


def turn_outcomes(game, player, *, start_pos: int | None = None,
                  start_jail: int | None = None,
                  start_doubles: int = 0):
    """Один собственный ход игрока.

    Возвращает ``(end_distribution, expected_cash)``:

    * ``end_distribution`` — словарь ``(position, jail_attempts) -> probability``;
    * ``expected_cash`` — ожидаемое изменение денег каждого игрока за ход.
    """
    if start_pos is None:
        start_pos = player.pos
    if start_jail is None:
        start_jail = player.jail

    profile = movement_profile(start_pos % BOARD_SIZE, start_jail,
                               start_doubles)
    active = active_players(game)
    active_count = len(active)
    expected = _zero_cash(game)

    # Прохождение «Вперёд» при обычных бросках, выходе из тюрьмы и карточках.
    expected[player.id] += 200.0 * profile.go_passes
    # Обязательный штраф после третьей неудачной попытки в тюрьме.
    expected[player.id] -= 50.0 * profile.jail_payments

    # Аренда и налоги по ожидаемым посещениям клеток.
    for index in range(BOARD_SIZE):
        normal = profile.normal_visits[index]
        station_card = profile.station_card_visits[index]
        utility_card = profile.utility_card_visits[index]
        if not (normal or station_card or utility_card):
            continue

        owner = game.owners[index]
        if owner == player.id:
            continue
        tile = BOARD[index]
        if owner >= 0:
            if game.mortgaged[index]:
                continue
            base_rent = rent_value(index, game.owners, game.levels,
                                   game.mortgaged, dice_sum=7)
            if not base_rent:
                continue
            if normal:
                amount = normal * base_rent
                expected[player.id] -= amount
                expected[owner] += amount
            if station_card:
                amount = station_card * 2 * base_rent
                expected[player.id] -= amount
                expected[owner] += amount
            if utility_card:
                amount = utility_card * UTILITY_CARD_RENT
                expected[player.id] -= amount
                expected[owner] += amount
        elif tile.kind == "tax":
            expected[player.id] -= normal * tile.price

    # Непосредственные денежные эффекты карточек. Ожидаемое число
    # вытягиваний каждого вида умножается на средний эффект карты.
    for draws, pool in ((profile.chance_draws, CHANCE_POOL),
                        (profile.chest_draws, CHEST_POOL)):
        if not draws:
            continue
        for card, probability in pool:
            weight = draws * probability
            if not weight:
                continue
            if "each" in card:
                amount = card["each"]
                expected[player.id] += weight * amount * (active_count - 1)
                for other in active:
                    if other.id != player.id:
                        expected[other.id] -= weight * amount
            elif "repair" in card:
                houses, hotels = game.buildings(player.id)
                cost = (houses * card["repair"][0]
                        + hotels * card["repair"][1])
                expected[player.id] -= weight * cost
            elif "gain" in card:
                expected[player.id] += weight * card["gain"]

    return dict(profile.end_distribution), tuple(expected)


def _next_active_id(game, player_id: int) -> int | None:
    active_ids = {p.id for p in active_players(game)}
    if not active_ids:
        return None
    for offset in range(1, len(game.players) + 1):
        candidate = (player_id + offset) % len(game.players)
        if candidate in active_ids:
            return candidate
    return None


def _forecast_schedule(game, considered_id: int, own_turns: int = 3):
    """Очередь ходов до завершения ``own_turns`` ходов игрока."""
    if game.phase == "end" or considered_id not in {
            p.id for p in active_players(game)}:
        return []

    # В этих фазах активный игрок ещё не завершил свой ход: он либо ещё не
    # бросал кубики, либо уже получил право на дополнительный бросок за дубль.
    if game.phase in ("roll", "reply", "transfer"):
        first_id = game.active
        first_doubles = game.doubles
    else:
        # buy/auction/debt: основной бросок уже был. При дубле движок после
        # разрешения покупки/аукциона/долга вернёт ход тому же игроку.
        if game.doubles and not game.players[game.active].out:
            first_id = game.active
            first_doubles = game.doubles
        else:
            first_id = _next_active_id(game, game.active)
            first_doubles = 0
    if first_id is None:
        return []

    schedule = []
    own_count = 0
    current = first_id
    doubles = first_doubles
    while current is not None and own_count < own_turns:
        schedule.append((current, doubles))
        doubles = 0
        if current == considered_id:
            own_count += 1
        if own_count >= own_turns:
            break
        current = _next_active_id(game, current)
    return schedule


def forecast_features(game, player) -> tuple[float, float, float]:
    """Ожидаемое чистое изменение денег за 1, 2 и 3 собственных хода."""
    active = active_players(game)
    if game.phase == "end" or player.out or player not in active:
        return 0.0, 0.0, 0.0

    schedule = _forecast_schedule(game, player.id, own_turns=3)
    if not schedule:
        return 0.0, 0.0, 0.0

    if not hasattr(game, "_ml_cache"):
        return _forecast_direct(game, player, schedule, active)

    # Для каждого участника траектория вычисляется один раз на состояние
    # поля, даже когда мы считаем вероятность победы всех четырёх игроков.
    cache = game._ml_cache
    field = (tuple(game.owners), tuple(game.levels), tuple(game.mortgaged),
             tuple(p.id for p in active))
    moves = {}
    counts = defaultdict(int)
    net = 0.0
    results = []
    for player_id, doubles in schedule:
        mover = game.players[player_id]
        if player_id not in moves:
            key = ("moves", field, player_id, mover.pos, mover.jail, doubles)
            if key not in cache:
                table = cache.setdefault(("cash", field, player_id), {})
                start = ("starts", mover.pos, mover.jail, doubles)
                if start not in cache:
                    cache[start] = _starts(mover.pos, mover.jail, doubles)
                cache[key] = _three_turns(game, mover, doubles, table, cache[start])
            moves[player_id] = cache[key]
        net += moves[player_id][counts[player_id]][player.id]
        counts[player_id] += 1
        if player_id == player.id:
            results.append(net)

    return tuple(results)


def _forecast_direct(game, player, schedule, active):
    """Расчёт без кэша для генерации обучающих позиций и проверки оптимизации."""
    distributions = {
        p.id: {(p.pos, p.jail): 1.0}
        for p in active
    }
    net = 0.0
    results = []
    own_count = 0

    for player_id, start_doubles in schedule:
        mover = game.players[player_id]
        new_distribution = defaultdict(float)
        turn_cash = _zero_cash(game)
        for (pos, jail), state_probability in distributions[player_id].items():
            end_distribution, cash = turn_outcomes(
                game, mover, start_pos=pos, start_jail=jail,
                start_doubles=start_doubles,
            )
            for state, probability in end_distribution.items():
                new_distribution[state] += state_probability * probability
            _accumulate_cash(turn_cash, cash, state_probability)
        distributions[player_id] = dict(new_distribution)
        net += turn_cash[player.id]
        if player_id == player.id:
            own_count += 1
            results.append(net)

    if not results:
        return 0.0, 0.0, 0.0
    while len(results) < 3:
        results.append(results[-1])
    return tuple(results[:3])


def _accumulate_cash(expected: list[float], cash, probability: float) -> None:
    if probability:
        for index, amount in enumerate(cash):
            expected[index] += amount * probability


def _starts(pos, jail, doubles):
    """Распределение стартовых клеток на 3 хода. Не зависит от владельцев."""
    distribution = {(pos, jail): 1.0}
    starts = []
    for turn in range(3):
        starts.append(tuple(distribution.items()))
        if turn == 2:
            break
        following = defaultdict(float)
        for (start, remaining), weight in distribution.items():
            profile = movement_profile(start, remaining, doubles if turn == 0 else 0)
            for state, probability in profile.end_distribution:
                following[state] += weight * probability
        distribution = following
    return tuple(starts)


def _three_turns(game, mover, doubles, table, starts):
    """Ожидаемые изменения денег всех игроков за каждый ход данного игрока."""
    steps = []
    for turn, states in enumerate(starts):
        cash = _zero_cash(game)
        for (pos, jail), weight in states:
            key = (pos, jail, doubles if turn == 0 else 0)
            if key not in table:
                _, table[key] = turn_outcomes(game, mover, start_pos=pos,
                                              start_jail=jail, start_doubles=key[2])
            _accumulate_cash(cash, table[key], weight)
        steps.append(cash)
    return steps
