"""Правила учебной арены. Один вызов game.apply(action) — одно решение игрока."""
from dataclasses import dataclass, field
import tomllib

with open("config.toml", 'rb') as file:
    conf = tomllib.load(file)

def merge_dictionaries (source: dict[str, any], target: dict[str, any]):
    for key, value in source.items():
        if type(value) == "dict" and key in target and type(target[key]) == "dict":
            merge_dictionaries(value, target[key])
        else:
            target[key] = value


for entry in conf["imports"]:
    try:
        with open(conf["imports"][entry], 'rb') as file:
            extras = tomllib.load(file)
            merge_dictionaries(extras, conf)
    except FileNotFoundError:
        print("Отсутствует импортированный файл:", conf["imports"][entry])

MAP_NAME = conf["config"]["map"]
MAP = conf["maps"][MAP_NAME]

START_CASH = conf["config"]["start_cash"]
ROUND_LIMIT = conf["config"]["round_limit"]
UINT32 = 0xFFFFFFFF

@dataclass(frozen=True)
class Tile:
    name: str
    kind: str
    group: int = -1
    price: int = 0
    base: int = 0
    build: int = 0
    neighborhood: str | None = None
    color: str | None = None
    house_modifiers: tuple[int] = ()

BOARD_SIZE = MAP["size"]

def make_board():
    board: list[Tile] = []
    groups: dict[str, list[int]] = dict()
    for tile in MAP["tiles"]:
        grp = tile.get("group", -1)
        if grp not in groups:
            groups[grp] = []
        groups[grp].append(len(board))
        board.append(Tile(tile["name"], tile["type"], grp,
                     tile.get("deed_cost", 0), tile.get("rent", 0),
                     tile.get("house_cost", 0), tile.get("neighborhood", None),
                     tile.get("color", None),
                     (0, tile.get("house_1", 1), tile.get("house_2", 1), tile.get("house_3", 1), tile.get("house_4", 1))))
    return tuple(board), groups

BOARD, BOARD_GROUPS = make_board()
@dataclass
class Player:
    id: int
    name: str
    style: str = "simple"
    kind: str = "bot"
    cash: int = START_CASH
    pos: int = 0
    out: bool = False
    bot_params: dict = field(default_factory=dict)


def random_streams(seed):
    return dict(dice=seed & UINT32, event=(seed ^ 123451) & UINT32,
                bot=(seed ^ 993443) & UINT32)


class Game:
    def __init__(self, roster, seed=42, record=True):
        if not 2 <= len(roster) <= 4:
            raise ValueError("За столом должно быть от 2 до 4 участников.")
        self.players = [Player(id=i, **profile) for i, profile in enumerate(roster)]
        self.seed = seed
        self.rng = random_streams(seed)
        self.owners = [-1] * len(BOARD)
        self.levels = [0] * len(BOARD)
        self.active = 0
        self.round = 1
        self.phase = "roll"
        self.built = self.traded = False
        self.dice = self.last_move = self.auction = self.trade = None
        self.winner_ids = []
        self.end_type = None
        self.record = record
        self.events = []

    def random(self, stream):
        """Mulberry32. У кубиков, событий и ботов отдельные состояния генератора."""
        n = self.rng[stream] = (self.rng[stream] + 0x6D2B79F5) & UINT32
        t = ((n ^ (n >> 15)) * (n | 1)) & UINT32
        t ^= (t + (t ^ (t >> 7)) * (t | 61)) & UINT32
        return (t ^ (t >> 14)) / (UINT32 + 1)

    @property
    def actor(self):
        if self.phase == "auction":
            return self.players[self.auction["next"]]
        if self.phase == "reply":
            if self.trade.get("countered"):
                return self.players[self.trade["from"]]  # Покупатель отвечает на встречную цену.
            return self.players[self.trade["to"]]
        return self.players[self.active]

    def log(self, text, kind="game", player_id=None):
        if self.record:
            self.events.insert(0, dict(round=self.round, text=text, kind=kind,
                                       id=self.active if player_id is None else player_id))
            del self.events[200:]

    def rent(self, i):
        tile = BOARD[i]
        owner = self.owners[i]
        if owner < 0:
            return 0
        if all(self.owners[j] == owner for j in BOARD_GROUPS[tile.group]):
            houses = self.levels[i]
            return tile.base * tile.house_modifiers[houses]
        return tile.base

    def worth(self, player):
        capital = player.cash
        for index, tile in enumerate(BOARD):
            if self.owners[index] == player.id:
                capital += tile.price + self.levels[index] * tile.build
        return capital

    def developable(self, player: Player):
        return [i for i, tile in enumerate(BOARD)
                if all(self.owners[j] == player.id for j in BOARD_GROUPS[tile.group])
                and self.levels[i] < 2 and self.levels[i] == min(self.levels[j] for j in BOARD_GROUPS[tile.group])
                and player.cash >= tile.build]

    def sale_lots(self, player):
        return [i for i, owner in enumerate(self.owners)
                if owner >= 0 and owner != player.id
                and max(self.levels[j] for j in BOARD_GROUPS[BOARD[i].group]) == 0]

    def actions(self):
        """Доступные типы действий. Цену и конкретный участок проверяет apply."""
        player = self.actor
        if self.phase == "end":
            return []
        if self.phase == "buy":
            if player.cash >= BOARD[player.pos].price:
                return ["buy", "auction"]
            return ["auction"]
        if self.phase == "auction":
            return ["bid", "pass"]
        if self.phase == "reply":
            choices = ["accept", "reject"]
            buyer = self.players[self.trade["from"]]
            if not self.trade.get("countered") and buyer.cash > self.trade["price"]:
                choices.append("counter")
            return choices
        choices = ["roll"]
        if not self.built and self.developable(player):
            choices.append("build")
        if not self.traded and player.cash >= 10 and self.sale_lots(player):
            choices.append("offer")
        return choices

    def _finish(self, reason):
        self.phase, self.end_type = "end", reason
        live = [p for p in self.players if not p.out]
        top = max(self.worth(p) for p in live)
        self.winner_ids = [p.id for p in live if self.worth(p) == top]
        self.log("Партия завершена.", "end")

    def _advance(self):
        self.auction = self.trade = None
        if sum(not p.out for p in self.players) == 1:
            self._finish("survival")
            return
        while True:
            self.active = (self.active + 1) % len(self.players)
            if self.active == 0:
                if self.round == ROUND_LIMIT:
                    self._finish("capital")
                    return
                self.round += 1
            if not self.players[self.active].out:
                break
        self.phase = "roll"
        self.built = self.traded = False

    def _pay(self, player, amount, recipient=None):
        paid = min(player.cash, amount)
        player.cash -= paid
        if recipient is not None:
            recipient.cash += paid
        if paid < amount:
            player.out = True
            for i, owner in enumerate(self.owners):
                if owner == player.id:
                    self.owners[i], self.levels[i] = -1, 0
            self.log(f"{player.name} выбывает. Имущество вернулось городу.", "end", player.id)

    def _roll(self, player):
        # Два последовательных вызова одного генератора.
        first = 1 + int(self.random("dice") * 6)
        second = 1 + int(self.random("dice") * 6)
        self.dice = [first, second]
        start = player.pos
        distance = sum(self.dice)
        player.pos = (start + distance) % len(BOARD)
        if start + distance >= len(BOARD):
            player.cash += 90
            self.log(f"{player.name} проходит старт и получает 90.", "cash")
        self.last_move = {"from": start, "to": player.pos, "id": player.id}
        tile = BOARD[player.pos]
        self.log(f"{player.name}: {self.dice[0]} + {self.dice[1]} → {tile.name}.", "move")
        if tile.kind == "lot":
            owner = self.owners[player.pos]
            if owner < 0:
                self.phase = "buy"
                return
            if owner != player.id:
                cost = self.rent(player.pos)
                self.log(f"{player.name} платит аренду {cost} игроку «{self.players[owner].name}».", "cash")
                self._pay(player, cost, self.players[owner])
        elif tile.kind == "income_tax":
            self.log(f"{player.name} платит налог 65.", "cash")
            self._pay(player, 65)
        elif tile.kind == "chance":
            gain = (-55, -30, 35, 65)[int(self.random("event") * 4)]
            reason = "Городской грант" if gain > 0 else "Ремонт улицы"
            self.log(f"{reason}: {gain:+d} для игрока «{player.name}».", "cash")
            if gain > 0:
                player.cash += gain
            else:
                self._pay(player, -gain)
        elif tile.kind in ("fest", "station", "community_chest"):
            gain = 35 if tile.kind == "fest" else 25
            player.cash += gain
            self.log(f"{player.name} получает {gain}.", "cash")
        self._advance()

    def _acquire(self, player, lot, price):
        player.cash -= price
        self.owners[lot] = player.id
        self.log(f"{player.name} покупает «{BOARD[lot].name}» за {price}.", "buy", player.id)

    def _next_bidder(self, start):
        a = self.auction
        for offset in range(len(self.players)):
            player = self.players[(start + offset) % len(self.players)]
            if (not a["dropped"][player.id] and player.id != a["leader"]
                    and not player.out and player.cash >= a["bid"] + 10):
                a["next"] = player.id
                return
        if a["leader"] >= 0:
            self._acquire(self.players[a["leader"]], a["lot"], a["bid"])
        else:
            self.log(f"На «{BOARD[a['lot']].name}» не нашлось покупателей.")
        self._advance()

    def apply(self, action):
        """Применяет разрешённое действие. При отказе состояние остаётся прежним."""
        if not isinstance(action, dict) or action.get("type") not in self.actions():
            return False
        kind = action["type"]
        player = self.actor
        lot = action.get("lot")
        if kind == "roll":
            self._roll(player)
        elif kind == "buy":
            tile = BOARD[player.pos]
            self._acquire(player, player.pos, tile.price)
            self._advance()
        elif kind == "build":
            if type(lot) is not int or lot not in self.developable(player):
                return False
            player.cash -= BOARD[lot].build
            self.levels[lot] += 1
            self.built = True
            self.log(f"{player.name} строит на участке «{BOARD[lot].name}».", "build")
        elif kind == "offer":
            price = action.get("price")
            if (type(lot) is not int or lot not in self.sale_lots(player)
                    or type(price) is not int or not 1 <= price <= player.cash):
                return False
            self.trade = {"from": player.id, "to": self.owners[lot], "lot": lot, "price": price}
            self.phase, self.traded = "reply", True
            self.log(f"{player.name} предлагает {price} за «{BOARD[lot].name}».", "trade")
        elif kind == "counter":
            deal = self.trade
            price = action.get("price")
            if type(price) is not int or not deal["price"] < price <= self.players[deal["from"]].cash:
                return False
            deal.update(price=price, countered=True)
            self.log(f"{player.name} называет встречную цену {price}.", "trade", player.id)
        elif kind in ("accept", "reject"):
            deal = self.trade
            if kind == "accept":
                self.players[deal["to"]].cash += deal["price"]
                self._acquire(self.players[deal["from"]], deal["lot"], deal["price"])
            else:
                self.log(f"{player.name} отклоняет предложение.", "trade", player.id)
            self.phase, self.trade = "roll", None
        elif kind == "auction":
            self.auction = dict(lot=player.pos, bid=0, leader=-1, next=0,
                                dropped=[p.out for p in self.players])
            self.phase = "auction"
            self.log(f"Аукцион: «{BOARD[player.pos].name}».", "auction")
            self._next_bidder(player.id + 1)
        elif kind in ("bid", "pass"):
            a = self.auction
            if kind == "bid":
                amount = action.get("amount", a["bid"] + 10)
                if type(amount) is not int or amount % 10 or not a["bid"] + 10 <= amount <= player.cash:
                    return False
                a["bid"], a["leader"] = amount, player.id
            else:
                a["dropped"][player.id] = True
            self._next_bidder(player.id + 1)
        return True
