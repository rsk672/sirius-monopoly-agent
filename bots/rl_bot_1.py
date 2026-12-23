"""RL-бот ``rl_bot_1``: план до ближайшего броска и аукционная стратегия.

Стратегия использует только существующие правила движка и общую
Softmax-модель из ``ml/data/model.json``:

* в фазе покупки сравнивает прямую покупку и аукцион по трём прогнозам
  ``ml.auction.forecast_auction``; при нехватке денег получает их законными
  банковскими операциями;
* перед броском сравнивает немедленный бросок с планами подготовки
  (строительство, выкуп или выход из тюрьмы). Каждый план оценивается
  после одного броска, с усреднением по его возможным исходам;
* при нехватке денег на строительство, выкуп или штраф в тюрьме сначала
  получает требуемую сумму жадным алгоритмом ``ml.actions.plan_funding``;
* добровольный залог и добровольная продажа построек без непосредственной
  потребности в деньгах не рассматриваются; они используются только как шаги
  получения необходимых средств по `plan_funding` или в фазе долга;
* в фазе долга выбирает законную операцию получения средств по модели;
* в фазе перевода заложенного объекта сравнивает его выкуп и сохранение
  залога, в фазе ответа на предложение — только принятие и отказ;
* на аукционе повышает предыдущую ставку на 10, пока следующая ставка не
  превышает рассчитанный предел ``B_i^(2)`` и имеющиеся наличные.

Все проверки выполняются на независимых копиях партии: исходная позиция и
её генераторы случайных чисел не изменяются.
"""
from __future__ import annotations

from copy import copy
from pathlib import Path
from typing import Any

from engine import BOARD, GROUPS
from ml.actions import (
    CannotRaiseFundsError,
    available_actions,
    choose_best_action,
    evaluate_action,
    plan_funding,
    required_cash,
)
from ml.auction import (
    AuctionBidRounds,
    calculate_bid_rounds,
    choose_auction_action_from_model,
    financial_capacity,
    forecast_auction,
)
from ml.model import SoftmaxModel
from ml.snapshot import copy_game, state_fingerprint

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL_PATH = PROJECT_ROOT / "ml" / "data" / "model.json"
BOT_CODE = "rl"
BOT_NAME = "RL-бот"

MIN_AUCTION_BID = 10
AUCTION_BID_STEP = 10
BAIL_COST = 50


def _action_key(action: dict[str, Any]) -> tuple:
    """Хешируемый ключ действия для исключения дублей в переборе."""
    return tuple(sorted(action.items()))


class RLBot1:
    """Стратегия RL-бота первой версии.

    ``model_path`` — путь к JSON-файлу обученной Softmax-модели. Если путь не
    передан, используется ``ml/data/model.json`` в корне проекта.
    """

    def __init__(self, model_path: str | Path | None = None,
                 reserve: int | float | None = None):
        # Интерфейс и турниры передают ``reserve`` всем эвристическим ботам.
        # RL-бот выбирает действия по Softmax-модели, поэтому параметр
        # принимается для совместимости с существующим GUI/API и не влияет
        # на его решения.
        del reserve
        if model_path is None:
            path = DEFAULT_MODEL_PATH
        else:
            if not isinstance(model_path, (str, Path)):
                raise ValueError("model_path должен быть строкой или путём.")
            path = Path(model_path)
            if not path.is_absolute():
                root_candidate = PROJECT_ROOT / path
                if root_candidate.is_file() or not path.is_file():
                    path = root_candidate
        if not path.is_file():
            raise FileNotFoundError(
                f"Файл ML-модели не найден: {path}. "
                "Обучите модель командой python3 -m ml.train_softmax."
            )
        self.model_path = path
        self.model = SoftmaxModel.load(path)
        # Кэш расчёта максимальных ставок на время одного аукциона.
        self._auction_cache: dict[tuple, AuctionBidRounds] = {}
        # Следующие шаги выбранного плана и ожидаемая позиция перед каждым.
        self._roll_plan: list[tuple[tuple, dict[str, Any]]] = []

    # ------------------------------------------------------------------
    # Копирование стратегии при моделировании действий
    # ------------------------------------------------------------------

    def __deepcopy__(self, memo):
        """Не копировать модель и кэш при ``copy_game`` для проверок.

        Модель неизменяема, а кэш аукционных ставок можно заполнить заново.
        Исходная стратегия и её кэш при этом не изменяются.
        """
        clone = type(self).__new__(type(self))
        memo[id(self)] = clone
        clone.model_path = self.model_path
        clone.model = self.model
        clone._auction_cache = {}
        clone._roll_plan = [(state, dict(step)) for state, step in self._roll_plan]
        return clone

    # ------------------------------------------------------------------
    # Вход в стратегию
    # ------------------------------------------------------------------

    def choose_action(self, game) -> dict[str, Any]:
        """Выбрать одно законное действие для текущего игрока."""
        if self._roll_plan:
            expected, step = self._roll_plan[0]
            if (game.phase == "roll" and state_fingerprint(game) == expected
                    and step in available_actions(game)):
                self._roll_plan.pop(0)
                return dict(step)
            # Партия пошла иначе. Ничего из прежнего плана не выполняем.
            self._roll_plan.clear()

        # Кэш принадлежит только одному решению и его гипотетическим веткам.
        # Исходная партия и другие боты его не видят.
        game = copy(game)
        game._ml_cache = {}
        phase = game.phase
        if phase == "end":
            raise ValueError("Партия завершена, действия недоступны.")
        if phase == "buy":
            return self._choose_buy(game)
        if phase == "auction":
            return self._choose_auction(game)
        if phase == "debt":
            return self._choose_debt(game)
        if phase == "transfer":
            return self._choose_transfer(game)
        if phase == "reply":
            return self._choose_reply(game)
        if phase == "roll":
            return self._choose_roll(game)
        raise ValueError(f"Неизвестная фаза партии: {phase!r}.")

    # ------------------------------------------------------------------
    # Фаза покупки: прямое приобретение или аукцион
    # ------------------------------------------------------------------

    def _choose_buy(self, game) -> dict[str, Any]:
        player = game.actor
        forecast = forecast_auction(self.model, game, bot_id=player.id)
        if forecast.chosen_action.get("type") == "buy":
            price = forecast.bank_price
            if player.cash >= price:
                return {"type": "buy"}
            try:
                plan = plan_funding(self.model, game, price)
            except CannotRaiseFundsError:
                return {"type": "auction"}
            if plan:
                return dict(plan[0])
            # Прямая покупка уже подтверждена прогнозом, но на всякий случай
            # не возвращаем незаконное действие.
            if player.cash >= price:
                return {"type": "buy"}
        return {"type": "auction"}

    # ------------------------------------------------------------------
    # Аукцион
    # ------------------------------------------------------------------

    def _auction_state_key(self, game) -> tuple:
        """Ключ экономического состояния партии для кэша ставок.

        Ставка, лидер и очередь хода в активном аукционе меняются, но не
        влияют на признаки и вероятности приобретения лота. Владельцы,
        уровни, залоги, деньги, позиции и тюрьма игроков учитываются.
        """
        return (
            game.round,
            game.active,
            tuple(game.owners),
            tuple(game.levels),
            tuple(game.mortgaged),
            tuple(
                (player.cash, player.pos, player.jail, player.out)
                for player in game.players
            ),
        )

    def _auction_rounds(self, game) -> AuctionBidRounds:
        lot = int(game.auction["lot"])
        key = (self._auction_state_key(game), lot)
        rounds = self._auction_cache.get(key)
        if rounds is None:
            rounds = calculate_bid_rounds(self.model, game, lot=lot)
            if len(self._auction_cache) >= 64:
                self._auction_cache.clear()
            self._auction_cache[key] = rounds
        return rounds

    def _choose_auction(self, game) -> dict[str, Any]:
        rounds = self._auction_rounds(game)
        return choose_auction_action_from_model(
            self.model, game, rounds=rounds,
        )

    # ------------------------------------------------------------------
    # Фаза долга, перевода и ответа на предложение
    # ------------------------------------------------------------------

    def _choose_debt(self, game) -> dict[str, Any]:
        actions = available_actions(game)
        if not actions:
            raise ValueError("В фазе долга нет законных операций.")
        return choose_best_action(
            self.model, game, actions, allow_negative_balance=False,
        )

    def _choose_transfer(self, game) -> dict[str, Any]:
        actions = available_actions(game)
        if not actions:
            raise ValueError("В фазе перевода нет законных операций.")
        return choose_best_action(
            self.model, game, actions, allow_negative_balance=False,
        )

    def _choose_reply(self, game) -> dict[str, Any]:
        actions = [
            action for action in available_actions(game)
            if action.get("type") in ("accept", "reject")
        ]
        if not actions:
            raise ValueError("В фазе ответа нет законных действий.")
        return choose_best_action(self.model, game, actions)

    # ------------------------------------------------------------------
    # Фаза броска: обычные действия и действия с получением денег
    # ------------------------------------------------------------------

    @staticmethod
    def _structurally_buildable(game, player, lot: int) -> bool:
        """Можно ли построить на участке, если временно отвлечься от денег.

        Повторяет условия ``Game.developable`` по принадлежности группы,
        залогам, очереди застройки и запасу зданий, но не проверяет
        ``player.cash >= tile.build``.
        """
        tile = BOARD[lot]
        if tile.kind != "lot" or tile.build <= 0:
            return False
        group = GROUPS.get(tile.group, ())
        if not group:
            return False
        if any(game.owners[index] != player.id for index in group):
            return False
        if any(game.mortgaged[index] for index in group):
            return False
        if game.levels[lot] >= 5:
            return False
        levels = [game.levels[index] for index in group]
        if game.levels[lot] != min(levels):
            return False
        stock = game.stock()
        if game.levels[lot] == 4:
            return stock["hotels"] > 0
        return stock["houses"] > 0

    def _underfunded_actions(self, game, seen: set[tuple]) -> list[dict[str, Any]]:
        """Законные действия, которые требуют предварительного получения денег.

        Сюда попадают только покупка здания, выкуп залога и оплата штрафа в
        тюрьме, когда наличных сейчас не хватает. Добровольный залог сам по
        себе в этот список не входит.
        """
        player = game.actor
        capacity = financial_capacity(game, player)
        result: list[dict[str, Any]] = []

        if (player.jail > 0 and player.cash < BAIL_COST
                and capacity >= BAIL_COST):
            action = {"type": "bail"}
            if _action_key(action) not in seen:
                result.append(action)

        for lot in range(len(BOARD)):
            if self._structurally_buildable(game, player, lot):
                cost = BOARD[lot].build
                if player.cash < cost and capacity >= cost:
                    action = {"type": "build", "lot": lot}
                    if _action_key(action) not in seen:
                        result.append(action)

        for lot, tile in enumerate(BOARD):
            if (game.owners[lot] == player.id and game.mortgaged[lot]):
                cost = tile.mortgage + tile.interest
                if player.cash < cost and capacity >= cost:
                    action = {"type": "redeem", "lot": lot}
                    if _action_key(action) not in seen:
                        result.append(action)
        return result

    @staticmethod
    def _funding_excluded_lots(action: dict[str, Any]) -> frozenset[int]:
        """Объекты, которые нельзя трогать при сборе денег под действие.

        Для строительства нельзя закладывать или продавать постройки
        цветовой группы выбранного участка: иначе действие станет
        недопустимым по правилам движка.
        """
        if action.get("type") != "build":
            return frozenset()
        tile = BOARD[action["lot"]]
        return frozenset(GROUPS.get(tile.group, ()))

    def _prepare_roll_plan(self, game, goal):
        """Применить подготовку на копии. Бросок оставляем для оценки."""
        funding = []
        cost = required_cash(game, goal)
        if game.actor.cash < cost:
            try:
                funding = plan_funding(
                    self.model, game, cost,
                    excluded_lots=self._funding_excluded_lots(goal),
                )
            except CannotRaiseFundsError:
                return None

        probe = copy_game(game)
        plan = []
        for step in [*funding, goal]:
            plan.append((state_fingerprint(probe), step))
            if not probe.apply(step):
                return None
        plan.append((state_fingerprint(probe), {"type": "roll"}))
        return probe, plan

    def _choose_roll(self, game) -> dict[str, Any]:
        """Сравнить планы по ожидаемой оценке после ближайшего броска.

        У каждого плана одна цель, например постройка дома. Перед ней
        возможны несколько шагов финансирования. Последний шаг всегда roll.
        """
        roll = {"type": "roll"}
        actions = available_actions(game)
        if roll not in actions:
            raise ValueError("В фазе броска недоступен бросок.")

        # Те же цели, что и прежде. Залог и продажа — шаги финансирования.
        goals = [a for a in actions if a["type"] in ("build", "redeem", "bail", "release")]
        underfunded = self._underfunded_actions(game, {_action_key(a) for a in goals})
        if not goals and not underfunded:
            return roll

        best_score = evaluate_action(self.model, game, roll)
        best_action = roll
        for goal in goals + underfunded:
            prepared = self._prepare_roll_plan(game, goal)
            if prepared is None:
                continue
            probe, plan = prepared
            score = evaluate_action(self.model, probe, roll)
            if score > best_score:
                best_score = score
                _, best_action = plan[0]
                self._roll_plan = plan[1:]

        return best_action
