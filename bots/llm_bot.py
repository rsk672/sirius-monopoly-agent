"""Стратегия, которая просит LLM выбрать действие."""
import json

from bots.smart_bot import SmartBot
from engine import BOARD, GROUPS, STATIONS, UTILITIES, Game


# Действия без обязательных параметров: их можно выбрать без обращения к LLM.
SIMPLE_ACTIONS = {"roll", "buy", "auction", "pass", "accept", "reject",
                  "bail", "release", "keep_mortgage"}
# С запасом на короткое рассуждение модели и финальный JSON.
MAX_TOKENS = 768


class LLMBot:
    def __init__(self, reserve=0, write=False):
        if type(reserve) is not int or reserve < 0:
            raise ValueError("Резерв должен быть целым числом от нуля.")
        self.reserve = reserve
        self.write = write
        self.fallback = SmartBot(reserve)
        try:
            from openai import OpenAI
        except ImportError as error:
            raise ValueError("Для языкового бота установите пакет openai.") from error
        self.client = OpenAI(
            base_url="http://localhost:3000/v1",
            api_key="none",
            timeout=10.0,
            max_retries=0,
        )

    def _get_game_state_description(self, game: Game):
        player = game.actor
        lines = [
            f"you=player {player.id} ({player.name}, {player.kind})",
            f"phase={game.phase} round={game.round} cash={player.cash} pos={player.pos}",
        ]
        players = []
        for p in game.players:
            mark = " (you)" if p.id == player.id else ""
            players.append(
                f"{p.id}:{p.name}{mark}:{p.kind}:cash={p.cash}:pos={p.pos}:"
                f"{'out' if p.out else 'active'}"
                + (f":jail={p.jail}" if p.jail else ""))
        lines.append("players=" + "; ".join(players))
        if any(p.id != player.id and p.name == "Вы" for p in game.players):
            lines.append('note: "Вы" is the human player name shown in the GUI, not you.')

        tile = BOARD[player.pos]
        lines.append(f"current={player.pos}:{tile.name} ({tile.kind}) price={tile.price} rent={tile.base}")

        owned = []
        for i, owner in enumerate(game.owners):
            if owner >= 0:
                item = BOARD[i]
                owned.append(f"{i}:{item.name}:owner={owner}:level={game.levels[i]}"
                             + (":mortgaged" if game.mortgaged[i] else ""))
        if owned:
            lines.append("owned=" + ", ".join(owned))

        def mark(index):
            owner = game.owners[index]
            return "-" if owner < 0 else str(owner)

        groups = "; ".join(
            f"{group}[" + ",".join(f"{i}:{mark(i)}" for i in lots) + "]"
            for group, lots in GROUPS.items())
        stations = ",".join(f"{i}:{mark(i)}" for i in STATIONS)
        utilities = ",".join(f"{i}:{mark(i)}" for i in UTILITIES)
        lines.append(f"board(lot:owner,-=free,same owner=monopoly)={groups}; stations={stations}; utilities={utilities}")

        if game.phase == "auction":
            auction = game.auction
            lines.append(f"auction=lot:{auction['lot']}:{BOARD[auction['lot']].name} "
                         f"bid:{auction['bid']} leader:{auction['leader']}")
        elif game.phase == "reply":
            trade = game.trade
            lines.append(f"trade=lot:{trade['lot']}:{BOARD[trade['lot']].name} "
                         f"from:{trade['from']} to:{trade['to']} price:{trade['price']} "
                         f"countered:{trade.get('countered', False)}")
        elif game.phase == "debt":
            lines.append(f"debts={game.debts}")
        elif game.phase == "transfer":
            trade = game.trade
            lines.append(f"transfer=lot:{trade['lot']}:{BOARD[trade['lot']].name} price:{trade['price']}")

        bank = {kind: lots for kind, lots in game.bank_options().items() if lots}
        if bank:
            lines.append(f"bank={bank}")

        actions = game.actions()
        choices = []
        if "bid" in actions:
            auction = game.auction
            low = auction["bid"] + 10
            choices.append(f"bid_amount={low}..{player.cash}" if low <= player.cash
                           else "bid_amount=none")
        if "counter" in actions:
            deal = game.trade
            high = game.trade_limit(game.players[deal["from"]], deal["lot"])
            choices.append(f"counter_price={deal['price'] + 1}..{high}")
        if "build" in actions:
            lots = {i: BOARD[i].build for i in game.developable(player)}
            if lots:
                choices.append(f"build={lots}")
        if "offer" in actions:
            lots = {}
            for i in game.sale_lots(player):
                limit = game.trade_limit(player, i)
                if limit >= 1:
                    lots[i] = limit
            if lots:
                choices.append(f"offer_max_price={lots}")
        if "sell" in actions:
            lots = {}
            for i in game.own_sale_lots(player):
                limits = {p.id: game.trade_limit(p, i) for p in game.players
                          if p.id != player.id and not p.out and game.trade_limit(p, i) >= 1}
                if limits:
                    lots[i] = limits
            if lots:
                choices.append(f"sell_max_price={lots}")
        if choices:
            lines.append("choices=" + "; ".join(choices))
        return "\n".join(lines)

    @staticmethod
    def _format_hint(actions):
        hints = ['no-param actions: {"type":"<name>"}']
        bank_kinds = [k for k in ("mortgage", "redeem", "sell_building", "sell_group")
                      if k in actions]
        if bank_kinds:
            hints.append("/".join(bank_kinds) + ': add "lot":N (N from bank[kind])')
        if "build" in actions:
            hints.append('build: add "lot":N (N from build)')
        if "bid" in actions:
            hints.append('bid: {"type":"bid","amount":A} (A in bid_amount)')
        if "offer" in actions:
            hints.append('offer: {"type":"offer","lot":N,"price":P} (P<=offer_max_price[N])')
        if "sell" in actions:
            hints.append('sell: {"type":"sell","lot":N,"buyer":B,"price":P} '
                         '(P<=sell_max_price[N][B])')
        if "counter" in actions:
            hints.append('counter: {"type":"counter","price":P} (P in counter_price)')
        return "Action JSON: " + "; ".join(hints) + "."

    def _valid_action(self, game, action, actions):
        if not isinstance(action, dict) or action.get("type") not in actions:
            return False
        kind = action["type"]
        player = game.actor
        lot = action.get("lot")
        if kind in ("mortgage", "redeem", "sell_building", "sell_group"):
            return type(lot) is int and lot in game.bank_options().get(kind, {})
        if kind == "build":
            return type(lot) is int and lot in game.developable(player)
        if kind == "bid":
            auction = game.auction
            amount = action.get("amount", auction["bid"] + 10)
            return type(amount) is int and auction["bid"] < amount <= player.cash
        if kind == "offer":
            price = action.get("price")
            return (type(lot) is int and lot in game.sale_lots(player)
                    and type(price) is int and 1 <= price <= game.trade_limit(player, lot))
        if kind == "sell":
            buyer, price = action.get("buyer"), action.get("price")
            return (type(lot) is int and lot in game.own_sale_lots(player)
                    and type(buyer) is int and 0 <= buyer < len(game.players)
                    and buyer != player.id and not game.players[buyer].out
                    and type(price) is int
                    and 1 <= price <= game.trade_limit(game.players[buyer], lot))
        if kind == "counter":
            deal = game.trade
            price = action.get("price")
            limit = game.trade_limit(game.players[deal["from"]], deal["lot"])
            return type(price) is int and deal["price"] < price <= limit
        return True

    def choose_action(self, game: Game):
        player = game.actor
        actions = game.actions()
        # Не тратим запрос к модели, если выбора нет.
        if len(actions) == 1 and actions[0] in SIMPLE_ACTIONS:
            return {"type": actions[0]}

        budget = player.cash - self.reserve
        state_desc = self._get_game_state_description(game)

        prompt = f"""
You are player {player.id} ({player.name}), a Monopoly player. Maximize your total capital (cash + property value).
In the state below you are marked "(you)". Never act as another player.
Cash: {player.cash}. Keep at least {self.reserve} in reserve, so effective budget: {budget}.
State:
{state_desc}
Available: {actions}

Reason in at most two short sentences, then output only one compact JSON action from Available as the last line. No extra prose.
{self._format_hint(actions)}
"""
        messages = [
            {"role": "system", "content": "You are a Monopoly expert. Think in at most two short sentences, then reply with only one compact JSON action."},
            {"role": "user", "content": prompt}
        ]
        if self.write:
            print("=== LLM request ===", flush=True)
            for message in messages:
                print(f"[{message['role']}]\n{message['content']}\n", flush=True)

        try:
            response = self.client.chat.completions.create(
                model="gemma-4-26B-A4B-it-GGUF:UD-IQ3_S",
                messages=messages,
                temperature=0,
                max_tokens=MAX_TOKENS,
            )
            finish = getattr(response.choices[0], "finish_reason", None)
            message = response.choices[0].message
            if self.write:
                print(f"=== LLM response (finish={finish}) ===", flush=True)
                if finish == "length":
                    print(f"LLM warning: response cut off at max_tokens={MAX_TOKENS}", flush=True)
                if getattr(message, "reasoning_content", None):
                    print(f"[thinking]\n{message.reasoning_content}\n", flush=True)
                if getattr(message, "reasoning", None):
                    print(f"[reasoning]\n{message.reasoning}\n", flush=True)
            text = message.content or ""
            if self.write:
                print(f"[assistant]\n{text}\n", flush=True)
                if hasattr(message, "model_dump"):
                    extra = {k: v for k, v in message.model_dump().items()
                             if k not in ("role", "content", "reasoning_content", "reasoning") and v}
                    if extra:
                        print(f"[other fields]\n{json.dumps(extra, ensure_ascii=False, default=str)}\n", flush=True)
            decoder = json.JSONDecoder()
            action = None
            i = 0
            while True:
                i = text.find("{", i)
                if i < 0:
                    break
                try:
                    value, end = decoder.raw_decode(text, i)
                    if isinstance(value, dict):
                        action = value
                    i = max(end, i + 1)
                except json.JSONDecodeError:
                    i += 1

            # Проверка: подходит ли выбранное действие под текущую фазу игры
            if self._valid_action(game, action, actions):
                return action
            if action is not None and self.write:
                print(f"LLM invalid action: {action}", flush=True)
        except Exception as error:
            if self.write:
                print(f"LLM Error: {error}")

        # Если LLM ошибся или нет связи, играем простой стратегией.
        return self.fallback.choose_action(game)
