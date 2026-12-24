"""Исполнитель решений: технические шаги локальны, стратегию выбирает агент."""

from time import monotonic
from bots.experienced_bot import ExperiencedBot
from bots.llm import agent
from bots.llm.decision_log import DecisionLog
from bots.llm.memory import Memory
from bots.llm.tools import cash_reserve, evaluate_trade, opening_limit
from bots.llm.diagnostics import ModelError, log, safe_text, provider_diagnostic
from bots.llm.state import forced_action, menu, resolve, snapshot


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
        reconsider_auctions=False,
        llm_debt=False,
        llm_redeem=False,
    ):
        self.settings = agent.settings()
        self.memory = Memory(memory_mode)
        self._last_comparison = None
        self.feedback = None
        self.decision_log = DecisionLog(self.settings.get("LLM_LOG_DIR", "logs/llm"))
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
        self._opening_cap = 0
        self._cap = None
        self._reconsidered = False

    def start_game(self, game, player):
        self._last_comparison = None
        self.memory = Memory(self.memory.mode)
        self.feedback = None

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
                context = self.memory.context(game, self.feedback)
                if context:
                    state["memory"] = context
                    report["memory"] = context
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
                    self._last_comparison,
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
            if "last_comparison" in report:
                self._last_comparison = report.pop("last_comparison")
            self.failed_requests += report.get("repaired_failures", 0)
            self.requests_used += report["requests"]
            self.tool_calls += report["tool_calls"]
            report.update(requests_used=self.requests_used, ms=round(1000 * (monotonic() - start)))
            self.last_diagnostic = report

    def _fallback(self, game, options):
        self.fallback_count += 1
        action = self.fallback_bot.choose_action(game)
        # Резервный бот не знает о нашей памяти. Не отправляем старую цену повторно.
        if game.phase == "roll" and action["type"] in ("offer", "sell"):
            command = dict(action)
            command["action"] = command.pop("type")
            try:
                resolve(command, options)
            except ValueError:
                self.last_diagnostic["blocked_fallback_trade"] = action
                return {"type": "roll"}
        return action

    def _bid(self, game):
        a = game.auction
        if a is not self._auction:
            self._auction = a
            self._opening_cap = opening_limit(snapshot(game))
            self._cap = None
            self._reconsidered = False
        if a["bid"] >= game.actor.cash:
            return self._local(game, {"type": "pass"}, "Нельзя повысить ставку.")
        if self._cap is None and a["bid"] < self._opening_cap:
            action = self._bid_within_cap(a, self._opening_cap)
            return self._local(game, action, "Начальная ставка с запасом на ренту.")
        review = (
            self._cap is not None
            and self.reconsider_auctions
            and not self._reconsidered
            and a["bid"] >= self._cap
        )
        if self._cap is None or review:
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
            return self._bid_within_cap(a, self._cap)
        return self._local(game, self._bid_within_cap(a, self._cap), "Шаг в пределах потолка.")

    @staticmethod
    def _bid_within_cap(auction, cap):
        if auction["bid"] >= cap:
            return {"type": "pass"}
        amount = min(auction["bid"] + 10, cap)
        return {"type": "bid", "amount": amount}

    def choose_action(self, game):
        response = self.memory.observe(game)
        if response:
            self.feedback = response
        previous_fallbacks = self.fallback_count
        action = self._choose_action(game)
        fallback = self.fallback_count > previous_fallbacks
        report = self.last_diagnostic
        if response:
            report["feedback"] = response
        # Согласие на покупку и реальный переход собственности — разные события.
        if not fallback and report.get("model_action"):
            self.feedback = None
            if action == report["model_action"] or (game.phase == "auction" and action["type"] == "bid"):
                self.memory.remember(game, action, report.get("note", {}))
            else:
                report.pop("note", None)
        if game.phase == "auction":
            self.last_diagnostic["opening_cap"] = self._opening_cap
        self.decision_log.write(game, self.last_diagnostic, action, fallback)
        return action

    def _check_sale(self, game, options, action):
        """Проверяем итоговую цену продавца, даже если модель считала другую сделку."""
        kind = action["type"]
        if kind == "sell":
            args = dict(lot=action["lot"], player=action["buyer"], price=action["price"])
        elif kind in ("accept", "counter") and game.trade["to"] == game.actor.id:
            args = dict(price=action.get("price", game.trade["price"]))
        else:
            return action

        facts = evaluate_trade(snapshot(game), options, game.trade_history, **args)
        blocked = facts["price"] < facts["min_sale_price"]
        self.last_diagnostic["sale_check"] = dict(
            lot=facts["lot"], buyer=facts["buyer"], price=facts["price"],
            seller_capital_delta=facts["seller_capital_delta"], blocked=blocked,
            min_sale_price=facts["min_sale_price"],
        )
        if blocked:
            return {"type": "roll" if kind == "sell" else "reject"}
        return action

    def _choose_action(self, game):
        phase = game.phase
        if phase == "auction":
            return self._bid(game)
        if (phase == "debt" and not self.llm_debt) or (phase == "transfer" and not self.llm_redeem):
            return self._local(
                game, self.fallback_bot.choose_action(game), "Долг или залог: локальное правило."
            )
        if phase == "roll" and not self.llm_redeem and "redeem" in game.actions():
            b, p = self.fallback_bot, game.actor
            cash = cash_reserve(snapshot(game))
            lot = b._pick_redeem(game, p, cash, complete_only=True)
            # Не тратим деньги на одиночный участок перед возможной стройкой.
            if lot is None and "build" not in game.actions():
                lot = b._pick_redeem(game, p, cash, complete_only=False)
            if lot is not None:
                return self._local(game, {"type": "redeem", "lot": lot}, "Локальный выкуп залога.")
        opts = menu(game, llm_debt=self.llm_debt, llm_redeem=self.llm_redeem)
        forced = forced_action(opts)
        if forced is not None:
            return self._local(game, forced, "Единственный вариант.")
        choice = self._model(game, opts)
        if choice is None:
            choice = self._fallback(game, opts)
        return self._check_sale(game, opts, choice)
