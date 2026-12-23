"""Снимки игровой позиции: независимое копирование и восстановление RNG.

В движке нет штатного save/load: всё состояние партии хранится в атрибутах
``Game`` и объектов игроков (включая их стратегии и RNG). Здесь собраны
операции, нужные для генерации продолжений и для проверки гипотетических
действий бота.
"""
from __future__ import annotations

from copy import copy, deepcopy
from dataclasses import dataclass, field
from pathlib import Path
import pickle
from random import Random
from typing import Any

from engine import Game, Player, UINT32, random_streams


@dataclass
class GameSnapshot:
    """Отделённая от живого объекта копия партии."""

    game: Game
    meta: dict[str, Any] = field(default_factory=dict)


def _deepcopy_game(game: Game) -> Game:
    """Глубокая копия партии без сохранения ссылки на logger.

    ``logger`` может быть замыканием или объектом с блокировкой, который не
    обязан поддерживать глубокое копирование. В снимке он не нужен, поэтому
    в memo заранее подменяем его на ``None``.
    """
    memo = {id(game.logger): None} if game.logger is not None else None
    clone = deepcopy(game, memo)
    clone.logger = None
    return clone


def validate_seed(seed: int) -> int:
    """Проверить seed по тем же правилам, что и конструктор ``Game``."""
    if type(seed) is not int or not 0 <= seed <= UINT32:
        raise ValueError("Seed должен быть целым числом от 0 до 4294967295.")
    return seed


def reseed_game(game: Game, seed: int) -> Game:
    """Заново засеять RNG движка и RNG всех ботов.

    Изменяется только будущая случайность: состояние поля, игроков, фаз и
    стратегий остаётся прежним. Схема засева RNG бота совпадает с
    ``bots.base.Bot.__init__``.
    """
    validate_seed(seed)
    game.seed = seed
    game.rng = random_streams(seed)
    for player in game.players:
        if hasattr(player, "rng"):
            player.rng = Random(f"{seed}:bot:{player.name}")
    return game


def capture_game(game: Game, meta: dict[str, Any] | None = None) -> GameSnapshot:
    """Сделать независимый снимок текущего состояния партии.

    Копируются игроки, их стратегии и RNG, собственность, уровни зданий,
    залоги, долги, аукцион, сделки, счётчики и фаза. Исходная партия не
    изменяется.
    """
    clone = _deepcopy_game(game)
    return GameSnapshot(clone, dict(meta or {}))


def copy_game(game: Game, seed: int | None = None) -> Game:
    """Скопировать партию для моделирования действия.

    Внутренние копии одного решения RL-бота с _ml_cache хранят только
    состояние для game.apply. Между ними разделяется кэш вычислений.
    Обычные вызовы (включая датасет) копируют полную игру.

    Без ``seed`` RNG-потоки копируются как есть — это нужно, чтобы разыграть
    случайное действие из того же состояния. Если ``seed`` передан, будущая
    случайность копии пересоздаётся, как при восстановлении продолжения.
    """
    if seed is None and hasattr(game, "_ml_cache"):
        # Для одного game.apply нужны только данные игрового поля и игроков.
        # Стратегии, RNG ботов и журналы в симуляции одного действия не нужны.
        clone = copy(game)
        clone.logger = None
        clone.record = False
        clone.events, clone.trade_history = [], []
        clone.players = [
            Player(p.id, p.name, kind=p.kind, cash=p.cash, pos=p.pos, out=p.out,
                   jail=p.jail, tokens=list(p.tokens), last_roll=list(p.last_roll))
            for p in game.players
        ]
        for attr in ("rng", "owners", "levels", "mortgaged", "last_move", "sent_trades",
                     "bankruptcies", "bankruptcy_details", "winner_ids", "dice", "last_card"):
            setattr(clone, attr, copy(getattr(game, attr)))
        clone.debts = deepcopy(game.debts)
        clone.auction = deepcopy(game.auction)
        clone.trade = deepcopy(game.trade)
        return clone
    clone = _deepcopy_game(game)
    if seed is not None:
        reseed_game(clone, seed)
    return clone


def restore_game(snapshot: GameSnapshot, continuation_seed: int) -> Game:
    """Восстановить независимую копию снимка с новым будущим RNG.

    Состояние поля, игроков, стратегий и фаз полностью совпадает со
    снимком. Меняются только ``game.seed``, потоки ``game.rng`` и RNG
    каждого бота. Исходный снимок не изменяется.
    """
    validate_seed(continuation_seed)
    game = _deepcopy_game(snapshot.game)
    return reseed_game(game, continuation_seed)


def snapshot_to_bytes(snapshot: GameSnapshot | Game) -> bytes:
    """Сериализовать состояние партии для записи или передачи в процесс."""
    game = snapshot.game if isinstance(snapshot, GameSnapshot) else snapshot
    return pickle.dumps(game, protocol=pickle.HIGHEST_PROTOCOL)


def snapshot_from_bytes(data: bytes, continuation_seed: int | None = None) -> Game:
    """Загрузить партию из байтов.

    Если передан ``continuation_seed``, будущий RNG сразу пересоздаётся.
    Иначе RNG остаётся таким, каким был сохранён.
    """
    game = pickle.loads(data)
    game.logger = None
    if continuation_seed is not None:
        reseed_game(game, continuation_seed)
    return game


def save_snapshot(snapshot: GameSnapshot | Game, path: str | Path) -> int:
    """Записать снимок в бинарный файл и вернуть число записанных байт."""
    data = snapshot_to_bytes(snapshot)
    Path(path).write_bytes(data)
    return len(data)


def load_snapshot(path: str | Path, continuation_seed: int | None = None) -> Game:
    """Прочитать снимок из файла."""
    return snapshot_from_bytes(Path(path).read_bytes(), continuation_seed)


def _freeze(value: Any) -> Any:
    """Привести вложенные структуры состояния к хешируемому виду."""
    if isinstance(value, dict):
        return tuple(sorted((key, _freeze(item)) for key, item in value.items()))
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    if isinstance(value, set):
        return tuple(sorted(_freeze(item) for item in value))
    return value


def state_fingerprint(game: Game, include_rng: bool = False) -> tuple:
    """Краткая подпись состояния партии.

    По умолчанию RNG и seed не входят в подпись: она нужна для проверки,
    что копирование и продолжения не меняют само состояние позиции. При
    ``include_rng=True`` добавляется состояние всех генераторов случайных
    чисел.
    """
    state = (
        tuple(game.owners),
        tuple(game.levels),
        tuple(game.mortgaged),
        tuple(game.debts),
        _freeze(game.auction),
        _freeze(game.trade),
        _freeze(game.sent_trades),
        game.active,
        game.round,
        game.phase,
        game.built,
        game.trade_count,
        game.doubles,
        tuple(game.dice) if game.dice is not None else None,
        _freeze(game.last_move),
        _freeze(game.last_card),
        tuple((p.id, p.name, p.kind, p.cash, p.pos, p.out, p.jail,
               tuple(p.tokens), tuple(p.last_roll))
              for p in game.players),
        tuple(game.winner_ids),
        game.end_type,
        _freeze(game.bankruptcies),
    )
    if not include_rng:
        return state
    player_rng = tuple(
        _freeze(player.rng.getstate()) if hasattr(player, "rng") else None
        for player in game.players
    )
    return state + (
        game.seed,
        _freeze(game.rng),
        player_rng,
    )
