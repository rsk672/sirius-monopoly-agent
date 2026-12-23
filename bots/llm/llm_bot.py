"""Исполнитель решений: технические шаги локальны, стратегию выбирает агент."""

from time import monotonic
from bots.experienced_bot import ExperiencedBot
from bots.llm import agent
from bots.llm.diagnostics import ModelError, log, safe_text, provider_diagnostic
from bots.llm.state import menu, resolve, snapshot


def _count(value, name, minimum):
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 6:
        value = int(value)
    if type(value) is not int or not minimum <= value <= 999999:
        raise ValueError(f"{name}: ожидается целое число от {minimum} до 999999.")
    return value


class LLMBot:
    def __init__(
        self,
        use_tools=None,
        *,
        max_requests=None,
        max_calls_per_decision=None,
        reconsider_auctions=False,
        llm_debt=False,
        llm_redeem=False,
    ):
        self.settings = agent.settings()
        for v in (reconsider_auctions, llm_debt, llm_redeem):
            if type(v) is not bool:
                raise ValueError("Экспериментальные переключатели должны быть true или false.")
        if use_tools is not None and type(use_tools) is not bool:
            raise ValueError("use_tools должен быть true или false.")
        self.use_tools = (
            self.settings["OPENROUTER_USE_TOOLS"].lower() in ("1", "true", "yes")
            if use_tools is None
            else use_tools
        )
        self.max_requests = _count(
            self.settings["OPENROUTER_MAX_REQUESTS"] if max_requests is None else max_requests,
            "max_requests",
            0,
        )
        self.max_calls_per_decision = _count(
            self.settings["OPENROUTER_MAX_CALLS_PER_DECISION"]
            if max_calls_per_decision is None
            else max_calls_per_decision,
            "max_calls_per_decision",
            1,
        )
        self.llm_debt = llm_debt
        self.llm_redeem = llm_redeem
        self.reconsider_auctions = reconsider_auctions
        self.fallback_bot = ExperiencedBot()
        self.requests_used = self.failed_requests = self.model_decisions = self.local_decisions = 0
        self.tool_calls = self.fallback_count = self.budget_exhaustions = 0
        self.last_diagnostic = None
        self._auction = None
        self._cap = 0
        self._reconsidered = False

    def start_game(self, game, player):
        """Совместимость с общей подготовкой ботов. Сеть не нужна."""

    def _local(self, game, action, reason):
        self.local_decisions += 1
        self.last_diagnostic = dict(
            round=game.round,
            player=game.actor.id,
            phase=game.phase,
            skipped=reason,
            requests=0,
            requests_used=self.requests_used,
        )
        return action

    def _model(self, game, options):
        remaining = min(self.max_requests - self.requests_used, self.max_calls_per_decision)
        report = dict(
            requests=0,
            tool_calls=0,
            model=safe_text(self.settings["OPENROUTER_MODEL"], self.settings["OPENROUTER_API_KEY"]),
            provider=safe_text(
                self.settings["OPENROUTER_PROVIDER"], self.settings["OPENROUTER_API_KEY"]
            ),
            round=game.round,
            player=game.actor.id,
            phase=game.phase,
        )
        start = monotonic()
        try:
            if remaining <= 0:
                self.budget_exhaustions += 1
                report["skipped"] = "Исчерпан бюджет партии."
                return None
            try:
                state = snapshot(game)
                if game.phase == "auction" and self._reconsidered:
                    state["previous_limit"] = self._cap
                result = agent.decide(
                    state,
                    options,
                    list(game.trade_history),
                    self.settings,
                    self.use_tools,
                    remaining,
                    report,
                )
            except (ModelError, ValueError, TypeError, KeyError, RecursionError) as err:
                if report["requests"]:
                    self.failed_requests += 1
                # Не выводим текст ответа или исходный HTTP-запрос.
                report["error"] = (
                    str(err) if isinstance(err, ModelError) else "Неверный формат ответа модели."
                )
                tag = provider_diagnostic(getattr(err, "detail", ""))
                log.warning(
                    "Раунд %s · %s · %s/%s · %s: %s · %s · %s",
                    game.round,
                    game.phase,
                    report["model"],
                    report["provider"] or "авто",
                    report.get("step", "настройки"),
                    report["error"],
                    tag,
                    report.get("params", ""),
                )
                return None
            if report.get("repaired_failures"):
                log.info(
                    "Раунд %s · %s: решение исправлено после %s",
                    game.round,
                    game.phase,
                    report["repair_reason"],
                )
            self.model_decisions += 1
            return result
        finally:
            self.failed_requests += report.get("repaired_failures", 0)
            self.requests_used += report["requests"]
            self.tool_calls += report["tool_calls"]
            report.update(requests_used=self.requests_used, ms=round(1000 * (monotonic() - start)))
            self.last_diagnostic = report

    def _fallback(self, game):
        self.fallback_count += 1
        return self.fallback_bot.choose_action(game)

    def _bid(self, game):
        a = game.auction
        fresh = a is not self._auction
        if fresh:
            self._auction = a
            self._reconsidered = False
        if a["bid"] >= game.actor.cash:
            return self._local(game, {"type": "pass"}, "Нельзя повысить ставку.")
        review = (
            not fresh
            and self.reconsider_auctions
            and not self._reconsidered
            and a["bid"] >= self._cap
        )
        if fresh or review:
            if review:
                self._reconsidered = True
            choice = self._model(game, menu(game))
            if choice is None:
                # На весь оставшийся аукцион берём ровно потолок резервного бота.
                self.fallback_count += 1
                self._cap = min(
                    game.actor.cash, self.fallback_bot._max_bid(game, game.actor, a["lot"])
                )
            else:
                self._cap = choice.get("amount", 0)
            return self._bid_within_cap(a)
        return self._local(game, self._bid_within_cap(a), "Шаг в пределах потолка.")

    def _bid_within_cap(self, auction):
        amount = auction["bid"] + 1
        return {"type": "bid", "amount": amount} if amount <= self._cap else {"type": "pass"}

    def choose_action(self, game):
        phase = game.phase
        if phase == "auction":
            return self._bid(game)
        if (phase == "debt" and not self.llm_debt) or (phase == "transfer" and not self.llm_redeem):
            return self._local(
                game, self.fallback_bot.choose_action(game), "Долг или залог: локальное правило."
            )
        if phase == "roll" and not self.llm_redeem and "redeem" in game.actions():
            b, p = self.fallback_bot, game.actor
            cash = b._reserve(game, p)
            lot = b._pick_redeem(game, p, min(cash, 50), complete_only=True)
            if lot is None:
                lot = b._pick_redeem(game, p, cash, complete_only=False)
            if lot is not None:
                return self._local(game, {"type": "redeem", "lot": lot}, "Локальный выкуп залога.")
        opts = menu(game, llm_debt=self.llm_debt, llm_redeem=self.llm_redeem)
        if len(opts) == 1 and not ({"price", "amount"} & opts[0].keys()):
            return self._local(game, resolve({"id": 0}, opts), "Единственный вариант.")
        choice = self._model(game, opts)
        return choice if choice is not None else self._fallback(game)
