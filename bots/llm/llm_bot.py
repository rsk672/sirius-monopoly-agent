"""Исполнитель решений: технические шаги локальны, стратегию выбирает агент."""

from time import monotonic
from bots.llm import agent
from bots.llm.decision_log import DecisionLog
from bots.llm.memory import Memory
from bots.llm.diagnostics import ModelError, log, safe_text, provider_diagnostic
from bots.llm.state import forced_action, menu, snapshot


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
        memory_mode="plan",
        style=None,
        reconsider_auctions=False,
    ):
        self.settings = agent.settings()
        if style is None:
            style = self.settings.get("LLM_STYLE", "")
        if not isinstance(style, str) or len(style) > 400:
            raise ValueError("Стиль игры должен быть строкой до 400 символов.")
        self.style = safe_text(style.strip(), self.settings["OPENROUTER_API_KEY"])
        self.memory = Memory(memory_mode)
        self.feedback = None
        self.decision_log = DecisionLog(self.settings.get("LLM_LOG_DIR", "logs/llm"))
        if type(reconsider_auctions) is not bool:
            raise ValueError("reconsider_auctions должен быть true или false.")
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
        self.reconsider_auctions = reconsider_auctions
        self.requests_used = self.failed_requests = self.model_decisions = self.local_decisions = 0
        self.tool_calls = self.fallback_count = self.budget_exhaustions = 0
        self.last_diagnostic = None
        self._auction = None
        self._cap = None
        self._reconsidered = False

    def start_game(self, game, player):
        self.memory = Memory(self.memory.mode)
        self.feedback = None
        self._auction = self._cap = None
        self._reconsidered = False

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
                if self.style:
                    state["_style"] = self.style
                    report["style"] = self.style
                context = self.memory.context(game, self.feedback)
                if context:
                    state["memory"] = context
                    report["memory"] = context
                    if self.memory.samples:
                        # Полный журнал нужен только инструментам. В запрос попадут сводки.
                        state["_samples"] = tuple(self.memory.samples.values())
                if game.phase == "auction" and self._cap is not None:
                    state["previous_limit"] = report["previous_limit"] = self._cap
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
            report["model_action"] = result
            self.model_decisions += 1
            return result
        finally:
            self.failed_requests += report.get("repaired_failures", 0)
            self.requests_used += report["requests"]
            self.tool_calls += report["tool_calls"]
            report.update(requests_used=self.requests_used, ms=round(1000 * (monotonic() - start)))
            self.last_diagnostic = report

    def _ask(self, game, options):
        decision = self._model(game, options)
        if decision is None:
            self.decision_log.write(game, self.last_diagnostic, None)
            reason = self.last_diagnostic.get("error") or self.last_diagnostic.get("skipped")
            raise ValueError(f"Ход не сделан. {reason or 'Нет ответа модели.'}")
        return decision

    def _bid(self, game):
        """Первое решение всегда у модели. Ставки исполняют только её поручение."""
        auction = game.auction
        if auction is not self._auction:
            self._auction, self._cap = auction, None
            self._reconsidered = False
        review = (self.reconsider_auctions and self._cap is not None
                  and not self._reconsidered and auction["bid"] >= self._cap)
        if self._cap is None or review:
            choice = self._ask(game, menu(game))
            self._reconsidered = review
            self._cap = choice.get("amount", 0)
            return self._bid_within_cap(auction, self._cap)
        move = self._bid_within_cap(auction, self._cap)
        return self._local(game, move, f"Исполнение лимита модели {self._cap}.")

    @staticmethod
    def _bid_within_cap(auction, cap):
        if auction["bid"] >= cap:
            return {"type": "pass"}
        return {"type": "bid", "amount": min(auction["bid"] + 10, cap)}

    def choose_action(self, game):
        response = self.memory.observe(game)
        if response:
            self.feedback = response
        if game.phase == "auction":
            action = self._bid(game)
        else:
            options = menu(game)
            forced = forced_action(options)
            if forced is not None:
                action = self._local(game, forced, "Единственный вариант.")
            else:
                action = self._ask(game, options)
        report = self.last_diagnostic
        if self.feedback:
            report["feedback"] = self.feedback
        if report.get("model_action"):
            self.feedback = None
            self.memory.remember(game, action, report.get("note", {}))
        if report.get("model_action") or game.phase != "auction":
            self.memory.record(game, report.get("model_action", action))
        self.decision_log.write(game, report, action)
        return action
