"""Генератор обучающего датасета по спецификации ТЗ.

Исходные позиции выбираются стратифицированно:

* по числу игроков в исходной партии (2, 3 и 4 — примерно поровну);
* по числу завершённых полных кругов (0..199 при ``round_limit=200``).

Из каждой исходной партии берётся ровно одна позиция. Позиция снимается
только в начале хода игрока: фаза ``roll``, отсутствие незавершённых дублей
и новый ключ ``(round, active)``. Игрок выбирается случайно среди допустимых
начал ходов целевого круга.

Для каждой позиции выполняется продолжение партии ботом experienced до победы
с единственным победителем. Ничьи отбрасываются, после чего запускаются
новые продолжения с новыми сидами, пока не наберётся заданное число
успешных продолжений.

Записи датасета сохраняются в JSONL и дописываются после каждой позиции,
поэтому повторный запуск продолжает сбор с уже обработанных позиций.
Для безопасного добавления новых позиций к уже собранному датасету служит
``--add N``: новые позиции получают уникальные ID и свободные блоки сидов.
Опция ``--until`` позволяет остановить сбор в заданное местное время; уже
записанные позиции сохраняются, а следующий запуск продолжит с них.
"""
from __future__ import annotations

import argparse
import base64
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from dataclasses import dataclass, replace
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
from random import Random
import time
from typing import Any, Callable

import engine as engine_module
from bots.bots import BotConfig, bot_step
from engine import Game, ROUND_LIMIT, UINT32

from ml.features import (
    FEATURE_SCHEMA_VERSION,
    feature_vector,
)
from ml.snapshot import (
    GameSnapshot,
    capture_game,
    restore_game,
    snapshot_from_bytes,
    snapshot_to_bytes,
)


DEFAULT_PLAYER_COUNTS = (2, 3, 4)
DEFAULT_POSITIONS = 10000
DEFAULT_CONTINUATIONS = 200
DEFAULT_BASE_SEED = 20260401
BOT_CODE = "experienced"
BOT_NAME_PREFIX = "Опытный бот"

# Сиды продолжений и исходных партий выделяются в непересекающиеся блоки
# на слот позиции. 65536 слотов * 65536 = 2^32; на каждый вид попыток
# отводится по 32768 сидов внутри блока.
SEED_BLOCK = 1 << 16
ATTEMPTS_PER_KIND = SEED_BLOCK // 2
MAX_SLOTS = (1 << 32) // SEED_BLOCK


def _compute_engine_version() -> str:
    """Краткая версия движка: хэш ``engine.py`` и ``config.toml``."""
    digest = hashlib.sha256()
    engine_path = Path(engine_module.__file__).resolve()
    digest.update(engine_path.read_bytes())
    config_path = engine_path.parent / "config.toml"
    if config_path.exists():
        digest.update(config_path.read_bytes())
    return digest.hexdigest()[:16]


ENGINE_VERSION = _compute_engine_version()


@dataclass(frozen=True)
class GenerationConfig:
    """Параметры генерации датасета."""

    positions: int = DEFAULT_POSITIONS
    player_counts: tuple[int, ...] = DEFAULT_PLAYER_COUNTS
    continuations: int = DEFAULT_CONTINUATIONS
    max_completed_round: int = ROUND_LIMIT - 1
    base_seed: int = DEFAULT_BASE_SEED
    workers: int = 1
    include_snapshot: bool = True


@dataclass(frozen=True)
class PositionSlot:
    """Одно стратифицированное место набора: (число игроков, круг)."""

    index: int
    position_id: str
    player_count: int
    completed_round: int


def _validate_config(config: GenerationConfig) -> None:
    if type(config.positions) is not int or config.positions < 0:
        raise ValueError("positions должен быть неотрицательным целым.")
    counts = tuple(config.player_counts)
    if (not counts or len(set(counts)) != len(counts)
            or any(type(n) is not int or not 2 <= n <= 4 for n in counts)):
        raise ValueError("player_counts должны быть уникальными числами от 2 до 4.")
    if type(config.continuations) is not int or config.continuations < 1:
        raise ValueError("continuations должно быть положительным целым.")
    if (type(config.max_completed_round) is not int
            or not 0 <= config.max_completed_round < ROUND_LIMIT):
        raise ValueError(
            f"max_completed_round должен быть от 0 до {ROUND_LIMIT - 1}.")
    if (type(config.base_seed) is not int
            or not 0 <= config.base_seed <= UINT32):
        raise ValueError("base_seed должен быть целым от 0 до 2^32-1.")
    if type(config.workers) is not int or config.workers < 1:
        raise ValueError("workers должен быть положительным целым.")
    if type(config.include_snapshot) is not bool:
        raise ValueError("include_snapshot должен быть bool.")


def _stable_seed(*parts: Any) -> int:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(str(part).encode("utf-8"))
        digest.update(b"\x1f")
    return int.from_bytes(digest.digest()[:4], "big")


def _split_evenly(total: int, buckets: int) -> list[int]:
    base, remainder = divmod(total, buckets)
    return [base + (1 if i < remainder else 0) for i in range(buckets)]


def build_slots(config: GenerationConfig) -> list[PositionSlot]:
    """Построить детерминированный стратифицированный список слотов."""
    _validate_config(config)
    counts = tuple(config.player_counts)
    if config.positions > MAX_SLOTS:
        raise ValueError(f"Поддерживается не более {MAX_SLOTS} позиций.")
    player_quotas = _split_evenly(config.positions, len(counts))
    rounds = list(range(config.max_completed_round + 1))
    slots: list[PositionSlot] = []

    for player_count, quota in zip(counts, player_quotas):
        base, remainder = divmod(quota, len(rounds))
        extra_rounds: set[int] = set()
        if remainder:
            rng = Random(_stable_seed(config.base_seed, "round-quota",
                                      player_count))
            extra_rounds = set(rng.sample(rounds, remainder))
        for completed_round in rounds:
            per_round = base + (1 if completed_round in extra_rounds else 0)
            for seq in range(per_round):
                position_id = (
                    f"n{player_count}-r{completed_round:03d}-{seq:02d}"
                )
                slots.append(PositionSlot(
                    index=len(slots),
                    position_id=position_id,
                    player_count=player_count,
                    completed_round=completed_round,
                ))
    return slots


def _source_seed(config: GenerationConfig, slot: PositionSlot,
                 attempt: int) -> int:
    if not 0 <= attempt < ATTEMPTS_PER_KIND:
        raise RuntimeError("Исчерпан лимит попыток исходной партии.")
    return (config.base_seed + slot.index * SEED_BLOCK + attempt) & UINT32


def _continuation_seed(config: GenerationConfig, slot: PositionSlot,
                       attempt: int) -> int:
    if not 0 <= attempt < ATTEMPTS_PER_KIND:
        raise RuntimeError("Исчерпан лимит попыток продолжения.")
    return (
        config.base_seed + slot.index * SEED_BLOCK
        + ATTEMPTS_PER_KIND + attempt
    ) & UINT32


def _selection_rng(config: GenerationConfig, slot: PositionSlot,
                   attempt: int) -> Random:
    return Random(_stable_seed(config.base_seed, "select", slot.position_id,
                               attempt))


def create_source_game(player_count: int, seed: int) -> Game:
    """Создать исходную партию из ботов experienced без записи событий."""
    players = [
        BotConfig(f"{BOT_NAME_PREFIX} {seat + 1}", BOT_CODE, {}).create(
            seat, seed,
        )
        for seat in range(player_count)
    ]
    return Game(players, seed, record=False)


def _is_new_turn_start(game: Game, seen: set[tuple[int, int]]) -> bool:
    """Проверить, что это чистое начало нового хода активного игрока."""
    if game.phase != "roll" or game.doubles != 0:
        return False
    if game.players[game.active].out:
        return False
    key = (game.round, game.active)
    if key in seen:
        return False
    seen.add(key)
    return True


def find_source_position(slot: PositionSlot, config: GenerationConfig,
                         attempt: int) -> tuple[GameSnapshot | None, int]:
    """Найти и снять одну позицию в целевом завершённом круге.

    Возвращает ``(snapshot, source_seed)`` или ``(None, source_seed)``, если
    партия завершилась раньше, чем начался ход в целевом круге.
    """
    source_seed = _source_seed(config, slot, attempt)
    game = create_source_game(slot.player_count, source_seed)
    target_round = slot.completed_round
    target_game_round = target_round + 1
    rng = _selection_rng(config, slot, attempt)
    seen: set[tuple[int, int]] = set()
    candidate_count = 0
    chosen: GameSnapshot | None = None

    while game.phase != "end" and game.round <= target_game_round:
        if (game.round == target_game_round
                and _is_new_turn_start(game, seen)):
            candidate_count += 1
            # Резервуарная выборка: равномерно среди всех начал ходов
            # целевого круга в этой партии.
            if rng.randrange(candidate_count) == 0:
                chosen = capture_game(game, meta={
                    "position_id": slot.position_id,
                    "source_game_id": f"src-{slot.position_id}-g{attempt:03d}",
                    "source_seed": source_seed,
                    "completed_rounds": target_round,
                })
        bot_step(game)
    return chosen, source_seed


def play_continuation(snapshot: GameSnapshot,
                      seed: int) -> tuple[int, ...]:
    """Восстановить позицию с новым сидом и доиграть партию."""
    game = restore_game(snapshot, seed)
    while game.phase != "end":
        bot_step(game)
    return tuple(game.winner_ids)


def generate_position_record(slot: PositionSlot,
                             config: GenerationConfig) -> dict:
    """Сгенерировать одну JSON-совместимую запись датасета."""
    source_attempt = 0
    while True:
        snapshot, source_seed = find_source_position(
            slot, config, source_attempt,
        )
        if snapshot is not None:
            break
        source_attempt += 1

    game = snapshot.game
    active_ids = [p.id for p in game.players if not p.out]
    features = {
        p.id: list(feature_vector(game, p))
        for p in game.players if not p.out
    }

    wins = {p.id: 0 for p in game.players}
    continuations = []
    valid = 0
    attempt = 0
    while valid < config.continuations:
        seed = _continuation_seed(config, slot, attempt)
        winner_ids = play_continuation(snapshot, seed)
        attempt += 1
        if len(winner_ids) != 1:
            # Ничья (несколько победителей) или некорректный исход:
            # в датасет не входит, запускается новое продолжение.
            continue
        winner_id = winner_ids[0]
        if winner_id not in wins or winner_id not in active_ids:
            raise RuntimeError(
                f"Победитель {winner_id} не является активным игроком.")
        wins[winner_id] += 1
        continuations.append({
            "id": f"{slot.position_id}-c{valid:03d}",
            "seed": seed,
            "winner_id": winner_id,
        })
        valid += 1

    players_payload = []
    for player in game.players:
        active = not player.out
        players_payload.append({
            "id": player.id,
            "active": active,
            "features": features[player.id] if active else None,
            "wins": wins[player.id],
        })

    record = {
        "position_id": slot.position_id,
        "source_game_id": f"src-{slot.position_id}-g{source_attempt:03d}",
        "source_seed": source_seed,
        "source_game_attempts": source_attempt + 1,
        "player_count": slot.player_count,
        "active_player_count": len(active_ids),
        "completed_rounds": slot.completed_round,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "engine_version": ENGINE_VERSION,
        "players": players_payload,
        "total_continuations": valid,
        "attempted_continuations": attempt,
        "discarded_draws": attempt - valid,
        "continuations": continuations,
    }
    if config.include_snapshot:
        record["snapshot_b64"] = base64.b64encode(
            snapshot_to_bytes(snapshot),
        ).decode("ascii")
    return record


def snapshot_from_record(record: dict,
                         continuation_seed: int | None = None) -> Game:
    """Восстановить снимок позиции из поля ``snapshot_b64`` записи."""
    if "snapshot_b64" not in record:
        raise KeyError("В записи нет сохранённого снимка позиции.")
    data = base64.b64decode(record["snapshot_b64"])
    return snapshot_from_bytes(data, continuation_seed)


def _read_existing_state(
    path: Path,
) -> tuple[set[str], list[dict[str, Any]]]:
    """Прочитать ID и метаданные сидов, исправив оборванный хвост JSONL."""
    if not path.exists():
        return set(), []
    raw = path.read_text(encoding="utf-8")
    if not raw:
        return set(), []
    lines = raw.splitlines(keepends=True)
    ids: set[str] = set()
    metadata: list[dict[str, Any]] = []
    good_parts: list[str] = []
    needs_rewrite = False
    for index, line in enumerate(lines):
        if not line.strip():
            good_parts.append(line)
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            trailing = "".join(lines[index + 1:])
            if trailing.strip():
                raise ValueError("Повреждена не последняя строка датасета.")
            # Аварийно оборванная последняя запись отбрасывается.
            needs_rewrite = True
            break
        position_id = record["position_id"]
        ids.add(position_id)
        metadata.append({
            "position_id": position_id,
            "source_seed": record.get("source_seed"),
            "source_game_attempts": record.get("source_game_attempts"),
        })
        normalized = line if line.endswith("\n") else line + "\n"
        if normalized != line:
            needs_rewrite = True
        good_parts.append(normalized)
    if needs_rewrite:
        path.write_text("".join(good_parts), encoding="utf-8")
    return ids, metadata


def _read_existing_position_ids(path: Path) -> set[str]:
    """Прочитать ID обработанных позиций и исправить оборванный хвост."""
    return _read_existing_state(path)[0]


def _decode_existing_seed_index(
    config: GenerationConfig,
    metadata: dict[str, Any],
) -> int | None:
    """Определить индекс слота (блок сидов) по source_seed записи."""
    source_seed = metadata.get("source_seed")
    if source_seed is None:
        return None
    if type(source_seed) is not int:
        raise ValueError("source_seed в существующей записи должен быть целым.")
    diff = (source_seed - config.base_seed) & UINT32
    index, attempt = divmod(diff, SEED_BLOCK)
    source_attempts = metadata.get("source_game_attempts")
    if (attempt >= ATTEMPTS_PER_KIND
            or (source_attempts is not None
                and attempt + 1 != source_attempts)):
        raise ValueError(
            "source_seed существующих записей не соответствует --seed; "
            "добавлять позиции с другим --seed нельзя."
        )
    if index >= MAX_SLOTS:
        raise ValueError("Индекс слота существующей записи вне диапазона.")
    return index


def _used_seed_blocks(
    config: GenerationConfig,
    metadata: list[dict[str, Any]],
    *,
    strict: bool,
) -> set[int]:
    """Собрать индексы блоков сидов, уже занятые записями датасета."""
    used: set[int] = set()
    for item in metadata:
        if item.get("source_seed") is None:
            if strict:
                raise ValueError(
                    f"У записи {item['position_id']} нет source_seed; "
                    "безопасное добавление невозможно."
                )
            continue
        try:
            index = _decode_existing_seed_index(config, item)
        except ValueError:
            if strict:
                raise
            # Старые/тестовые записи без согласованного source_seed не
            # мешают обычному возобновлению по position_id.
            continue
        if index is not None:
            used.add(index)
    return used


def _build_extension_slots(
    config: GenerationConfig,
    existing_ids: set[str],
    used_indices: set[int],
    count: int,
) -> list[PositionSlot]:
    """Построить ``count`` новых слотов с уникальными ID и блоками сидов."""
    if type(count) is not int or count < 0:
        raise ValueError("Количество добавляемых позиций должно быть >= 0.")
    if count == 0:
        return []
    target = len(existing_ids) + count
    if target > MAX_SLOTS:
        raise ValueError(
            f"С учётом добавления получится больше {MAX_SLOTS} позиций."
        )

    # Расширяем стратифицированный план до нужного размера и берём из него
    # только позиции, которых ещё нет в файле.
    new_slots: list[PositionSlot] = []
    for candidate_target in range(target, MAX_SLOTS + 1):
        plan = build_slots(replace(config, positions=candidate_target))
        new_slots = [
            item for item in plan if item.position_id not in existing_ids
        ]
        if len(new_slots) >= count:
            break
    else:
        raise ValueError("Не удалось подобрать новые позиции в пределах лимита.")
    selected = new_slots[:count]

    # Назначаем свободные индексы слотов, чтобы блоки сидов не пересекались
    # с уже использованными (даже если старый план перераспределил позиции).
    used = set(used_indices)
    next_index = 0
    result: list[PositionSlot] = []
    for item in selected:
        while next_index in used:
            next_index += 1
        if next_index >= MAX_SLOTS:
            raise ValueError("Не осталось свободных блоков сидов.")
        result.append(PositionSlot(
            index=next_index,
            position_id=item.position_id,
            player_count=item.player_count,
            completed_round=item.completed_round,
        ))
        used.add(next_index)
        next_index += 1
    return result


def parse_until(value: str, *, now: datetime | None = None) -> datetime:
    """Разобрать время окончания ``--until`` в локальном времени.

    Поддерживаются ``HH:MM``, ``HH:MM:SS`` (сегодня), а также ISO-дата-время
    ``YYYY-MM-DD HH:MM`` / ``YYYY-MM-DDTHH:MM[:SS]`` (при необходимости с
    часовым поясом). Время должно быть в будущем.
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError("--until требует непустое время.")
    text = value.strip()
    result: datetime | None = None
    if ":" in text and " " not in text and "T" not in text and "-" not in text:
        for fmt in ("%H:%M", "%H:%M:%S"):
            try:
                parsed_time = datetime.strptime(text, fmt).time()
            except ValueError:
                continue
            base_now = now if now is not None else datetime.now()
            result = datetime.combine(base_now.date(), parsed_time)
            if base_now.tzinfo is not None:
                result = result.replace(tzinfo=base_now.tzinfo)
            break
    if result is None:
        try:
            result = datetime.fromisoformat(text)
        except ValueError as error:
            raise ValueError(
                f"Не удалось разобрать время --until: {value!r}."
            ) from error
    if now is None:
        current = (
            datetime.now(result.tzinfo)
            if result.tzinfo is not None else datetime.now()
        )
    else:
        current = now
        if current.tzinfo is None and result.tzinfo is not None:
            current = current.replace(tzinfo=result.tzinfo)
        elif current.tzinfo is not None and result.tzinfo is None:
            result = result.replace(tzinfo=current.tzinfo)
        elif current.tzinfo is not None and result.tzinfo is not None:
            current = current.astimezone(result.tzinfo)
    if result <= current:
        raise ValueError(
            f"Время --until {value!r} должно быть в будущем."
        )
    return result

def _write_record(file, record: dict) -> None:
    file.write(json.dumps(record, ensure_ascii=False,
                          separators=(",", ":")))
    file.write("\n")
    file.flush()


def _generate_record_job(slot: PositionSlot,
                         config: GenerationConfig) -> dict:
    return generate_position_record(slot, config)


def generate_dataset(
    config: GenerationConfig,
    output_path: str | Path,
    *,
    resume: bool = True,
    progress: Callable[[int, int], None] | None = None,
    add: int = 0,
    deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict:
    """Сгенерировать датасет в JSONL с дозаписью и возобновлением.

    ``progress(generated_now, pending_total)`` вызывается после записи каждой
    новой позиции. При ``resume=True`` уже обработанные ``position_id`` не
    генерируются повторно; аварийно оборванная последняя строка отбрасывается.

    ``add > 0`` добавляет к существующему файлу ровно ``add`` новых позиций
    с уникальными ID и свободными блоками сидов, не меняя старые строки.
    ``deadline`` — момент по ``clock()``, после которого новые позиции больше
    не запускаются; уже выполняющиеся и готовые позиции дописываются.
    """
    _validate_config(config)
    if type(add) is not int or add < 0:
        raise ValueError("add должен быть неотрицательным целым.")
    if add > 0 and not resume:
        raise ValueError("add нельзя использовать при resume=False.")
    if deadline is not None:
        if (isinstance(deadline, bool)
                or not isinstance(deadline, (int, float))
                or not math.isfinite(float(deadline))):
            raise ValueError("deadline должен быть конечным числом.")
        deadline = float(deadline)
    if not callable(clock):
        raise ValueError("clock должен быть вызываемой функцией.")

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if resume:
        completed_ids, existing_metadata = _read_existing_state(output_path)
    else:
        output_path.write_text("", encoding="utf-8")
        completed_ids = set()
        existing_metadata = []

    if add > 0:
        used_indices = _used_seed_blocks(
            config, existing_metadata, strict=True,
        )
        pending = _build_extension_slots(
            config, completed_ids, used_indices, add,
        )
        slots_total = len(completed_ids) + len(pending)
        skipped = len(completed_ids)
    else:
        slots = build_slots(config)
        for slot in slots:
            if slot.index >= MAX_SLOTS:
                raise ValueError(
                    f"Поддерживается не более {MAX_SLOTS} позиций.")
        slots_total = len(slots)
        skipped = len(completed_ids)
        if len(completed_ids) >= config.positions:
            pending = []
        else:
            pending = [
                slot for slot in slots
                if slot.position_id not in completed_ids
            ]
            # Если план при увеличении positions перераспределил слоты,
            # доводим общее число записей ровно до config.positions.
            capacity = config.positions - len(completed_ids)
            pending = pending[:capacity]
            # Не допускаем повторного использования блока сидов, который
            # уже занят другой записью (например, после сдвига индексов
            # слотов при увеличении positions).
            used_indices = _used_seed_blocks(
                config, existing_metadata, strict=False,
            )
            next_index = 0
            adjusted: list[PositionSlot] = []
            for slot in pending:
                if slot.index in used_indices:
                    while next_index in used_indices:
                        next_index += 1
                    if next_index >= MAX_SLOTS:
                        raise ValueError("Не осталось свободных блоков сидов.")
                    slot = PositionSlot(
                        index=next_index,
                        position_id=slot.position_id,
                        player_count=slot.player_count,
                        completed_round=slot.completed_round,
                    )
                used_indices.add(slot.index)
                adjusted.append(slot)
            pending = adjusted

    pending_total = len(pending)
    generated = 0
    stopped_by_deadline = False

    def deadline_reached() -> bool:
        return deadline is not None and clock() >= deadline

    if pending_total and not deadline_reached():
        if config.workers == 1 or pending_total <= 1:
            with output_path.open("a", encoding="utf-8") as file:
                for slot in pending:
                    if deadline_reached():
                        stopped_by_deadline = True
                        break
                    record = generate_position_record(slot, config)
                    _write_record(file, record)
                    generated += 1
                    if progress is not None:
                        progress(generated, pending_total)
        else:
            with ProcessPoolExecutor(max_workers=config.workers) as pool:
                pending_iter = iter(pending)
                futures = {}

                def submit_next() -> bool:
                    nonlocal stopped_by_deadline
                    if deadline_reached():
                        stopped_by_deadline = True
                        return False
                    try:
                        slot = next(pending_iter)
                    except StopIteration:
                        return False
                    futures[pool.submit(
                        _generate_record_job, slot, config,
                    )] = slot
                    return True

                for _ in range(min(config.workers * 2, pending_total)):
                    if not submit_next():
                        break
                with output_path.open("a", encoding="utf-8") as file:
                    try:
                        while futures:
                            if deadline_reached():
                                stopped_by_deadline = True
                                for future in list(futures):
                                    if future.cancel():
                                        futures.pop(future)
                            if not futures:
                                break
                            done, _ = wait(
                                futures,
                                timeout=1.0 if deadline is not None else None,
                                return_when=FIRST_COMPLETED,
                            )
                            for future in done:
                                futures.pop(future, None)
                                record = future.result()
                                _write_record(file, record)
                                generated += 1
                                if progress is not None:
                                    progress(generated, pending_total)
                                submit_next()
                    except BaseException:
                        for future in futures:
                            future.cancel()
                        raise
    elif pending_total:
        stopped_by_deadline = True

    return {
        "output": str(output_path),
        "slots_total": slots_total,
        "positions_total": len(completed_ids) + generated,
        "skipped_existing": skipped,
        "generated": generated,
        "pending_total": pending_total,
        "pending_remaining": pending_total - generated,
        "stopped_by_deadline": stopped_by_deadline,
        **({"added_requested": add} if add > 0 else {}),
    }

def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Генерация обучающего датасета ML-бота в JSONL.",
    )
    parser.add_argument(
        "--output", type=Path,
        default=Path(__file__).resolve().parents[1] / "data" / "dataset.jsonl",
        help="Путь к JSONL-файлу датасета.",
    )
    parser.add_argument("--positions", type=int, default=DEFAULT_POSITIONS)
    parser.add_argument("--continuations", type=int,
                        default=DEFAULT_CONTINUATIONS)
    parser.add_argument("--max-completed-round", type=int,
                        default=ROUND_LIMIT - 1)
    parser.add_argument("--seed", type=int, default=DEFAULT_BASE_SEED)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--no-snapshot", action="store_true",
                        help="Не сохранять снимок исходной позиции.")
    parser.add_argument("--restart", action="store_true",
                        help="Перезаписать датасет, не возобновлять сбор.")
    parser.add_argument(
        "--add", type=int, default=0,
        help="Добавить N новых позиций к существующему датасету.",
    )
    parser.add_argument(
        "--until", type=str, default=None,
        help=("Остановиться в указанное локальное время: HH:MM, HH:MM:SS "
              "или ISO-дата-время (YYYY-MM-DD HH:MM)."),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    if args.add < 0:
        parser.error("--add должен быть неотрицательным целым.")
    if args.add > 0 and args.restart:
        parser.error("--add нельзя использовать вместе с --restart.")
    deadline = None
    if args.until is not None:
        try:
            until_dt = parse_until(args.until)
        except ValueError as error:
            parser.error(str(error))
        now_dt = (
            datetime.now(until_dt.tzinfo)
            if until_dt.tzinfo is not None else datetime.now()
        )
        deadline = time.monotonic() + max(
            0.0, (until_dt - now_dt).total_seconds(),
        )
    config = GenerationConfig(
        positions=args.positions,
        continuations=args.continuations,
        max_completed_round=args.max_completed_round,
        base_seed=args.seed,
        workers=args.workers,
        include_snapshot=not args.no_snapshot,
    )
    summary = generate_dataset(
        config, args.output, resume=not args.restart, add=args.add,
        deadline=deadline,
        progress=lambda done, total: print(
            f"Готово {done}/{total} новых позиций.", flush=True),
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
