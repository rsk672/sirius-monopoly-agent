"""Движок создаёт отдельный LLMBot для каждого места в каждой партии."""

# Чтобы сменить локальную стратегию, замени этот импорт, сохранив имя LocalBot.
from bots.analyzing_bot import AnalyzingBot as LocalBot
from bots.llm.agent import choose_reserve, choose_strategy, decide, tools_enabled, fast_mode_enabled, fast_request_available
from bots.llm.fast_policy import PythonPolicy
from bots.llm.diagnostics import log
from bots.llm.strategy import response_options, review_summary, roll_options, strategy_view
from bots.llm.tools import rent_risk, liquidity_forecast, acquisition_outlook
from engine import BOARD, GROUPS, ROUND_LIMIT, Game
from logs import ReserveLog


DEFAULT_RESERVE = 50
REVIEW_INTERVAL = 10


def observe(game: Game) -> dict:
    """Снимок публичных данных без имён, seed, генераторов и памяти ботов."""
    pos = game.actor.pos
    tile = BOARD[pos]
    streets = []
    other_properties = []
    for i, owner in enumerate(game.owners):
        if owner < 0:
            continue
        owned = {"id": i, "owner": owner, "mortgaged": game.mortgaged[i], "rent": game.rent(i)}
        if BOARD[i].kind == "lot":
            streets.append({**owned, "group": BOARD[i].group, "level": game.levels[i]})
        else:
            other_properties.append({**owned, "kind": BOARD[i].kind})

    return {
        "round": game.round,
        "phase": game.phase,
        "me": game.actor.id,
        "active": game.active,
        "doubles": game.doubles,
        "stock": game.stock(),
        "dice": list(game.dice) if game.dice else None,
        "players": [{"id": p.id, "pos": p.pos, "cash": p.cash, "worth": game.worth(p), "out": p.out,
                     "jail": p.jail} for p in game.players],
        "lot": {"id": pos, "name": tile.name, "kind": tile.kind, "price": tile.price,
                "group": tile.group, "group_lots": list(GROUPS.get(tile.group, ())),
                "base_rent": tile.base, "build_cost": tile.build},
        "board_size": len(BOARD),
        "start_bonus": 200,  # Выплата при переходе через старт в Game._move.
        "owned_streets": streets,
        "other_properties": other_properties,
        "choices": [a for a in game.actions() if a in ("buy", "auction")],
    }


class LLMBot:
    def __init__(self, use_tools=None, *, local_reserve=None, fast_mode=None):
        self.use_tools = tools_enabled() if use_tools is None else use_tools
        self.local_reserve = local_reserve
        self.fast_mode = fast_mode_enabled() if fast_mode is None else fast_mode
        self._fast_round = None
        self.fallback_bot = None
        self.requests_used = 0
        self.failed_requests = 0
        self.fallback_count = 0
        self.last_diagnostic = None
        self._auction = None
        self._bid_limit = None
        self._review_round = 0
        self._plan_round = 0
        self._menu_signature = None
        self._plan = None

    def _record_requests(self, report):
        self.requests_used += report["requests"]
        # Пустую первую попытку учитываем даже после удачного повтора.
        if report.get("retried_empty") or report.get("retried_tool_error"):
            self.failed_requests += 1
        if report["requests"] and "error" in report:
            self.failed_requests += 1

    def _opening_reserve(self, game, player):
        if self.local_reserve is not None:
            return self.local_reserve, "задан вручную"

        prices = [tile.price for tile in BOARD if tile.kind in ("lot", "station", "utility")]
        opening = {
            "seat": player.id, "players": len(game.players), "starting_cash": player.cash,
            "price_range": [min(prices, default=0), max(prices, default=0)], "round_limit": ROUND_LIMIT,
        }
        report = {}
        reserve = choose_reserve(opening, report=report, requests_used=self.requests_used)
        self._record_requests(report)
        if reserve is None:
            reason = report.get("skipped") or report["error"]
            return DEFAULT_RESERVE, f"по умолчанию · {reason}"
        return reserve, f"выбрала модель {report['model']}"

    def start_game(self, game, player):
        """Выбираем базовый резерв один раз, до первого хода за столом."""
        if self.fallback_bot is not None:
            return
        self._starting_cash = player.cash
        if self.fast_mode:
            self.local_reserve = DEFAULT_RESERVE if self.local_reserve is None else self.local_reserve
            self.fallback_bot = PythonPolicy(reserve=self.local_reserve)
            self._log_reserve(game, player, "fast · локальный резерв")
            return
        self.local_reserve, source = self._opening_reserve(game, player)
        self.fallback_bot = LocalBot(reserve=self.local_reserve)
        self._log_reserve(game, player, source)

    def _log_reserve(self, game, player, source):
        entry = ReserveLog(player, LocalBot.__name__, self.local_reserve, source)
        game.log(entry)
        log.info("Раунд %d · игрок %d · %s · запросов за партию %d",
                 game.round, player.id, entry, self.requests_used)

    def _review(self, game):
        if game.round % REVIEW_INTERVAL or self._review_round == game.round:
            return
        self._review_round = game.round
        previous = self.local_reserve
        report = {}
        view = review_summary(game, previous, self._starting_cash)
        reserve = choose_reserve(view, report=report, requests_used=self.requests_used)
        self._record_requests(report)
        if reserve is None:
            reason = report.get("skipped") or report["error"]
            source = f"пересмотр · оставлен прежний резерв · {reason}"
        else:
            self.local_reserve = reserve
            # Меняем сумму на том же экземпляре, сохраняя память о сделках.
            if hasattr(self.fallback_bot, "base_reserve"):
                self.fallback_bot.base_reserve = reserve
            elif hasattr(self.fallback_bot, "reserve"):
                self.fallback_bot.reserve = reserve
            source = f"пересмотр · было {previous} $ · выбрала модель {report['model']}"
        self._log_reserve(game, game.actor, source)

    def _strategy(self, game, options=None):
        view = strategy_view(game, self.local_reserve)
        if options is not None:
            view["options"] = dict(enumerate(options))
        report = {}
        tool_view = {**observe(game), **view} if self.use_tools else None
        result = choose_strategy(view, report=report, requests_used=self.requests_used, tool_view=tool_view)
        self._record_requests(report)
        report["requests_used"] = self.requests_used
        self.last_diagnostic = report
        if "error" in report:
            self.fallback_count += 1
        return result

    def _bid(self, game):
        # Движок создаёт отдельный словарь на каждый аукцион, даже для того же лота.
        auction = game.auction
        if self._auction is not auction:
            self._auction = auction
            self._bid_limit = self._strategy(game)
        if self._bid_limit is None:
            return self.fallback_bot.choose_action(game)
        amount = auction["bid"] + 1
        if amount > min(game.actor.cash, self._bid_limit):
            return {"type": "pass"}
        return {"type": "bid", "amount": amount}

    def _before_roll(self, game):
        self._review(game)
        if self._plan_round != game.round:
            self._plan_round = game.round
            options = roll_options(game, self.local_reserve)
            # Повторные предложения с теми же участниками и лотами не требуют
            # нового запроса до изменения позиции или пересмотра стратегии.
            signature = (
                game.round // REVIEW_INTERVAL,
                tuple((o["type"], o["lot"], o.get("buyer"), o.get("level"),
                       tuple(o.get("set_owners", ()))) for o in options),
            )
            if signature != self._menu_signature:
                self._menu_signature = signature
                self._plan = None
                if options:
                    self._plan = self._strategy(game, [{"type": "roll"}, *options])
                    if self._plan is not None:
                        return self._plan

        # После первого действия продолжаем ход локально. Не повторяем предложение,
        # которое уже сделал или отклонил агент.
        local = self.fallback_bot.choose_action(game)
        if not self._plan:
            return local
        if local["type"] in ("offer", "sell"):
            return {"type": "roll"}
        if self._plan["type"] == "build" and local["type"] == "build":
            district = BOARD[self._plan["lot"]].group
            for lot in game.developable(game.actor):
                if BOARD[lot].group == district and game.actor.cash - BOARD[lot].build >= self.local_reserve:
                    return {"type": "build", "lot": lot}
        return local

    def _local(self, game, action, reason):
        self.last_diagnostic = {
            "round": game.round, "player": game.actor.id, "lot": game.actor.pos,
            "skipped": reason, "requests": 0, "requests_used": self.requests_used,
        }
        log.info("Раунд %d · игрок %d · клетка %d · %s · %s · без запроса",
                 game.round, game.actor.id, game.actor.pos, reason, action["type"])
        return action

    def choose_action(self, game: Game) -> dict:
        self.last_diagnostic = None
        # Поддерживаем и игры, созданные напрямую через Game(...).
        if self.fallback_bot is None:
            self.start_game(game, game.actor)
        if self.fast_mode:
            return self._fast_action(game)
        if game.phase == "buy":
            return self._purchase(game)
        if game.phase == "roll":
            action = self._before_roll(game)
        elif game.phase == "auction":
            action = self._bid(game)
        elif game.phase in ("reply", "debt", "transfer"):
            options = response_options(game)
            if len(options) < 2:
                return self.fallback_bot.choose_action(game)
            action = self._strategy(game, options) or self.fallback_bot.choose_action(game)
        else:
            return self.fallback_bot.choose_action(game)

        report = self.last_diagnostic
        if report and ("skipped" in report or "error" in report):
            log.info("Раунд %d · игрок %d · %s · %s · локальное решение %s", game.round,
                     game.actor.id, report["topic"], report.get("skipped") or report["error"], action["type"])
        return action

    def _fast_action(self, game):
        """Local-first play: API only for ambiguous, pre-screened investments."""
        # Local proposal may update trade memory. Restore it if LLM selects another lot.
        prior_rounds = self.fallback_bot.offer_rounds.copy() if game.phase == "roll" else {}
        local = self.fallback_bot.choose_action(game)
        if game.phase not in ("buy", "roll"):
            return local
        if not fast_request_available(self.requests_used, early=game.round < 18):
            return local
        if game.phase == "buy":
            p, tile = game.actor, BOARD[game.actor.pos]
            if local["type"] != "buy" or "buy" not in game.actions():
                return local
            remaining = p.cash - tile.price
            if (self.fallback_bot._completes_monopoly(game,p,p.pos)
                    or self.fallback_bot._blocks_opponent_monopoly(game,p,p.pos)):
                return local
            view = observe(game)
            view.update(reserve=self.local_reserve, extended_tools=True)
            risk = liquidity_forecast(view)
            if remaining >= 200 and risk["shortfall_rolls"] == 0:
                return local
            report = {}
            action = decide(view,self.use_tools,report=report,requests_used=self.requests_used)
            self._record_requests(report)
            self.last_diagnostic=report
            report["requests_used"]=self.requests_used
            if action in ({"type":"buy"},{"type":"auction"}): return action
            if "error" in report: self.fallback_count += 1
            return local
        if self._fast_round == game.round:
            return local
        options = self.fallback_bot.strategic_options(game,local)
        if not options:
            return local
        self._fast_round=game.round
        view=strategy_view(game,self.fallback_bot._reserve(game,game.actor))
        view.update(fast_mode=True, options=dict(enumerate(options)))
        snapshot={**observe(game),**view,"extended_tools":True}
        # Compute tools locally; no second HTTP request is needed for these figures.
        for index,opt in view["options"].items():
            spend=opt.get("cost",opt.get("default_price",0))
            opt["liquidity"]=liquidity_forecast(snapshot,spend=spend)
            if opt["type"]=="offer":
                opt["acquisition"]=acquisition_outlook(snapshot,choice=index)
        tool_view=snapshot if self.use_tools else None
        report={}
        action=choose_strategy(view,report=report,requests_used=self.requests_used,tool_view=tool_view)
        self._record_requests(report)
        report["requests_used"]=self.requests_used
        self.last_diagnostic=report
        if "error" in report: self.fallback_count+=1
        if action is None: return local
        if action.get("type")=="offer":
            lot=action.get("lot")
            if type(lot) is not int or lot not in game.sale_lots(game.actor): return local
            if lot != local.get("lot"):
                # Preserve clearing on a new turn, but undo the unexecuted local offer.
                self.fallback_bot._offered.discard(local.get("lot"))
                key=(local.get("lot"),game.owners[local["lot"]])
                if key in prior_rounds: self.fallback_bot.offer_rounds[key]=prior_rounds[key]
                else: self.fallback_bot.offer_rounds.pop(key,None)
            self.fallback_bot._offered.add(lot)
            self.fallback_bot.offer_rounds[(lot,game.owners[lot])]=game.round
        return action

    def _purchase(self, game):
        view = observe(game)
        choices = view["choices"]
        if len(choices) == 1:
            return self._local(game, {"type": choices[0]}, "единственный вариант")
        if not choices:
            return self.fallback_bot.choose_action(game)

        # Выбираем один раз, чтобы при сбое модели не менять память бота повторно.
        local = self.fallback_bot.choose_action(game)
        risk = rent_risk(view)
        if local["type"] == "buy" and risk["cash_after_buy"] >= 200 and not risk["bad_rolls"]:
            return self._local(game, local, "достаточно денег после покупки")
        if local["type"] == "auction" and risk["cash_after_buy"] < self.local_reserve:
            return self._local(game, local, "после покупки останется меньше резерва")

        view["reserve"] = self.local_reserve
        report = {}
        action = decide(view, self.use_tools, report=report, requests_used=self.requests_used)
        self._record_requests(report)
        if "skipped" in report:
            return self._local(game, local, report["skipped"])
        report["requests_used"] = self.requests_used
        self.last_diagnostic = report
        if action in ({"type": "buy"}, {"type": "auction"}):
            return action

        self.fallback_count += 1
        # Без ответа модели не покупаем, если опасен хотя бы каждый шестой бросок.
        if risk["bad_rolls"] * 6 >= risk["total_rolls"]:
            action = {"type": "auction"}
        else:
            action = local
        log.info("Локальный бот · игрок %d · клетка %d · решение %s · риск аренды %d/%d",
                 game.actor.id, game.actor.pos, action["type"], risk["bad_rolls"], risk["total_rolls"])
        return action
