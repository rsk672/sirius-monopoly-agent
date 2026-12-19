"""Правила классической учебной версии «Монополии».

Один вызов ``game.apply(action)`` — одно решение игрока. Состояние остаётся
простым JSON-снимком, поэтому браузер может восстановить партию на сервере.
"""
from dataclasses import dataclass, field

from pathlib import Path
import tomllib

ROOT = Path(__file__).resolve().parent
with open(ROOT / "config.toml", 'rb') as file:
    conf = tomllib.load(file)

def merge_dictionaries(source: dict, target: dict):
    for key, value in source.items():
        if isinstance(value, dict) and key in target and isinstance(target[key], dict):
            merge_dictionaries(value, target[key])
        else:
            target[key] = value


for entry in conf["imports"]:
    try:
        with open(ROOT / conf["imports"][entry], 'rb') as file:
            extras = tomllib.load(file)
            merge_dictionaries(extras, conf)
    except FileNotFoundError:
        print("Отсутствует импортированный файл:", conf["imports"][entry])

MAP_NAME = conf["config"]["map"]
MAP = conf["maps"][MAP_NAME]

START_CASH = conf["config"]["start_cash"]
ROUND_LIMIT = conf["config"]["round_limit"]
UINT32 = 0xFFFFFFFF

CHANCE_CARDS = (
    {"title": "На поле Вперёд (+200$)", "move": 0},
    {"title": "На Площадь Маяковского", "move": 24},
    {"title": "На улицу Полянка", "move": 11},
    {"title": "Ближайшая коммуналка (10x кубики)", "utility": True},
    {"title": "Ближайшая ж/д (2x рента)", "weight": 2, "station": True},
    {"title": "Дивиденды Банка (+50$)", "gain": 50},
    {"title": "Карточка «Бесплатный выход из тюрьмы» (Шанс)", "token": True},
    {"title": "Назад на 3 клетки", "back": True},
    {"title": "Отправляйтесь в тюрьму", "jail": True},
    {"title": "Капитальный ремонт (25$/дом, 100$/отель)", "repair": [25, 100]},
    {"title": "Штраф за скорость (-15$)", "gain": -15},
    {"title": "На Рижскую ж/д", "move": 5},
    {"title": "Прогулка по Арбату", "move": 39},
    {"title": "Председатель совета (-50$ каждому)", "each": -50},
    {"title": "Выплата по ссуде (+150$)", "gain": 150},
)
CHEST_CARDS = (
    {"title": "На поле Вперёд (+200$)", "move": 0},
    {"title": "Ошибка банка в вашу пользу (+200$)", "gain": 200},
    {"title": "Оплата услуг врача (-50$)", "gain": -50},
    {"title": "Продажа акций (+50$)", "gain": 50},
    {"title": "Карточка «Бесплатный выход из тюрьмы» (Казна)", "token": True},
    {"title": "Отправляйтесь в тюрьму", "jail": True},
    {"title": "Праздничный фонд (+100$)", "gain": 100},
    {"title": "Возврат налога (+20$)", "gain": 20},
    {"title": "День рождения (+10$ от каждого)", "each": 10},
    {"title": "Страховка жизни (+100$)", "gain": 100},
    {"title": "Оплата больницы (-100$)", "gain": -100},
    {"title": "Оплата обучения (-50$)", "gain": -50},
    {"title": "Плата за консультацию (+25$)", "gain": 25},
    {"title": "Ремонт улиц (40$/дом, 115$/отель)", "repair": [40, 115]},
    {"title": "Конкурс красоты (+10$)", "gain": 10},
    {"title": "Наследство (+100$)", "gain": 100},
)


@dataclass(frozen=True)
class Tile:
    name: str
    kind: str
    group: int = -1
    price: int = 0
    base: int = 0
    build: int = 0
    rents: tuple = ()
    short: str | None = None


BOARD_SIZE = MAP["size"]


def make_board():
    board = []
    areas = {}
    aliases = {"community_chest": "chest", "income_tax": "tax", "luxury_tax": "tax"}
    for tile in MAP["tiles"]:
        kind = aliases.get(tile["type"], tile["type"])
        price = tile.get("deed_cost", {"income_tax": 200, "luxury_tax": 100}.get(tile["type"], 0))
        group, rents = -1, ()
        if kind == "lot":
            group = tile["group"]
            areas[group] = (tile.get("neighborhood", f"Группа {group}"), tile["color"])
            rents = tuple(tile[key] for key in ("rent", "house_1", "house_2", "house_3", "house_4", "hotel"))
        board.append(Tile(tile["name"], kind, group, price=price, base=tile.get("rent", 0),
                          build=tile.get("house_cost", 0), rents=rents, short=tile.get("short")))
    return tuple(board), areas


BOARD, AREAS = make_board()
GROUPS = {group: tuple(i for i, tile in enumerate(BOARD) if tile.group == group)
          for group in AREAS}
if MAP_NAME != "moscow":
    for card in CHANCE_CARDS:
        if card.get("move"):
            card["title"] = f'Перейдите на поле «{BOARD[card["move"]].name}»'

STATIONS = tuple(i for i, tile in enumerate(BOARD) if tile.kind == "station")
UTILITIES = tuple(i for i, tile in enumerate(BOARD) if tile.kind == "utility")


@dataclass
class Player:
    id: int
    name: str
    style: str = "simple"
    kind: str = "bot"
    cash: int = START_CASH
    pos: int = 0
    out: bool = False
    jail: int = 0  # Осталось попыток выбросить дубль
    tokens: list = field(default_factory=list)
    bot_params: dict = field(default_factory=dict)


def random_streams(seed):
    return dict(dice=seed & UINT32, event=(seed ^ 123451) & UINT32,
                bot=(seed ^ 993443) & UINT32)

class Log:
    def __str__(self) -> str:
        return "Ничего не произошло."

class EndLog(Log):
    def __str__(self) -> str:
        return "Партия окончена."

@dataclass
class BankrupcyLog(Log):
    player: Player
    def __str__(self) -> str:
        return f"Игрок {self.player.name} обанкротился. Имущество вернулось банку."

@dataclass
class GoToJailLog(Log):
    player: Player
    def __str__(self) -> str:
        return f"Игрок {self.player.name} отправляется в тюрьму."

@dataclass
class RepairLog(Log):
    player: Player
    cost: int
    def __str__(self) -> str:
        return f"Стоимость ремонта - {self.cost}."
    
@dataclass
class StartCashLog(Log):
    player: Player
    amount: int
    def __str__(self) -> str:
        return f"{self.player.name} получает {self.amount}$ за старт."
    
@dataclass
class JailRollLog(Log):
    player: Player
    first: int
    second: int
    def __str__(self) -> str:
        return f"{self.player.name}: {self.first}+{self.second}, остается в тюрьме."

@dataclass
class JailPaymentLog(Log):
    player: Player
    amount: int
    def __str__(self) -> str:
        return f"{self.player.name} платит {self.amount}$ за выход."

@dataclass
class JailExitLog(Log):
    player: Player
    def __str__(self) -> str:
        return f"{self.player.name} выходит из тюрьмы."

@dataclass
class RentRollLog(Log):
    player: Player
    roll: int
    def __str__(self) -> str:
        return f"Бросок для аренды - {self.roll} x 10."

@dataclass
class RentPaymentLog(Log):
    player: Player
    to: Player
    cost: int
    def __str__(self) -> str:
        return f"{self.player.name} платит аренду {self.cost} игроку {self.to.name}."

@dataclass
class TaxPaymentLog(Log):
    player: Player
    cost: int
    def __str__(self) -> str:
        return f"{self.player.name} платит налог {self.cost}."

@dataclass
class PurchaseLog(Log):
    player: Player
    lot: Tile
    cost: int
    def __str__(self) -> str:
        return f"{self.player.name} покупает \"{self.lot.name}\" за {self.cost}."

@dataclass
class UnsoldLotLog(Log):
    lot: Tile
    def __str__(self) -> str:
        return f"Для \"{self.lot.name}\" не нашлось покупателей."

@dataclass
class BuildLog(Log):
    player: Player
    lot: Tile
    new_levels: int
    def __str__(self) -> str:
        return f"{self.player.name} строит {'отель' if self.new_levels == 5 else 'дом ' + str(self.new_levels)} на \"{self.lot.name}\"."

@dataclass
class SellLog(Log):
    player: Player
    to: Player
    lot: Tile
    price: int
    def __str__(self) -> str:
        return f"{self.player.name} хочет продать \"{self.lot.name}\" за \"\"."

@dataclass
class CardLog(Log):
    player: Player
    kind: str
    card: dict[str, str]
    def __str__(self) -> str:
        return f"{self.kind}: {self.card["title"]}."

@dataclass
class MoveLog(Log):
    player: Player
    first: int
    second: int
    tile: Tile
    def __str__(self) -> str:
        return f"{self.player.name}: {self.first}+{self.second} - {self.tile.name}."

@dataclass
class OfferLog(Log):
    player: Player
    lot: Tile
    price: int
    def __str__(self) -> str:
        return f"{self.player.name} предлагает {self.price} за \"{self.lot.name}\"."

@dataclass
class CounterOfferLog(Log):
    player: Player
    price: int
    def __str__(self) -> str:
        return f"{self.player.name} называет встречную цену {self.price}."

@dataclass
class RejectOfferLog(Log):
    player: Player
    def __str__(self) -> str:
        return f"{self.player.name} отклоняет предложение."

@dataclass
class AuctionLog(Log):
    player: Player
    lot: Tile
    def __str__(self) -> str:
        return f"Аукцион: \"{self.lot.name}\"."

@dataclass
class BidLog(Log):
    player: Player
    amount: int
    def __str__(self) -> str:
        return f"{self.player.name}: ставка {self.amount}$."

@dataclass
class AuctionPassLog(Log):
    player: Player
    def __str__(self) -> str:
        return f"{self.player.name}: пас."


class Game:
    def __init__(self, players, seed=42, record=True, logger=print):
        self.players = players
        self.doubles = 0
        self.seed = seed
        self.rng = random_streams(seed)
        self.owners = [-1] * len(BOARD)
        self.levels = [0] * len(BOARD)
        self.active = 0
        self.round = 1
        self.phase = "roll"
        self.built = self.traded = False
        self.dice = self.last_move = self.auction = self.trade = None
        self.last_card = None
        self.winner_ids = []
        self.end_type = None
        self.record = record
        self.events = []
        self.logger = logger

    def random(self, stream):
        n = self.rng[stream] = (self.rng[stream] + 0x6D2B79F5) & UINT32
        t = ((n ^ (n >> 15)) * (n | 1)) & UINT32
        t ^= (t + (t ^ (t >> 7)) * (t | 61)) & UINT32
        return (t ^ (t >> 14)) / (UINT32 + 1)

    @property
    def actor(self):
        if self.phase == "auction":
            return self.players[self.auction["next"]]
        if self.phase == "reply":
            return self.players[self.trade["from"] if self.trade.get("countered") else self.trade["to"]]
        return self.players[self.active]

    def log(self, entry: Log):
        self.logger(entry)
        if self.record:
            self.events.insert(0, entry)
            del self.events[200:]

    def _group_complete(self, owner, group):
        return group >= 0 and all(self.owners[i] == owner for i in GROUPS[group])

    def rent(self, i):
        tile = BOARD[i]
        owner = self.owners[i]
        if owner < 0:
            return 0
        if tile.kind == "station":
            count = sum(self.owners[index] == owner for index in STATIONS)
            return (25, 50, 100, 200)[count - 1]
        if tile.kind == "utility":
            count = sum(self.owners[index] == owner for index in UTILITIES)
            return (10 if count == 2 else 4) * sum(self.dice or (7,))
        if tile.kind == "lot" and self._group_complete(owner, tile.group):
            return tile.rents[self.levels[i]] if self.levels[i] else 2 * tile.base
        return tile.base

    def worth(self, player):
        capital = player.cash
        for index, tile in enumerate(BOARD):
            if self.owners[index] == player.id:
                capital += tile.price + self.levels[index] * tile.build
        return capital

    def buildings(self, owner=None):
        levels = [level for i, level in enumerate(self.levels)
                  if owner is None or self.owners[i] == owner]
        return sum(n for n in levels if n < 5), levels.count(5)

    def stock(self):
        houses, hotels = self.buildings()
        return dict(houses=32 - houses, hotels=12 - hotels)

    def developable(self, player):
        stock = self.stock()
        result = []
        for i, tile in enumerate(BOARD):
            if (tile.kind == "lot" and self._group_complete(player.id, tile.group)
                    and self.levels[i] < 5 and player.cash >= tile.build):
                levels = [self.levels[j] for j in GROUPS[tile.group]]
                if self.levels[i] == min(levels) and stock["hotels" if self.levels[i] == 4 else "houses"]:
                    result.append(i)
        return result

    def sale_lots(self, player):
        return [i for i, tile in enumerate(BOARD)
                if tile.kind in ("lot", "station", "utility")
                and self.owners[i] >= 0 and self.owners[i] != player.id
                and not any(self.levels[j] for j in GROUPS.get(tile.group, ()))]

    def own_sale_lots(self, player):
        return [i for i, owner in enumerate(self.owners)
                if owner == player.id and not any(self.levels[j] for j in GROUPS.get(BOARD[i].group, ()))]

    def actions(self):
        player = self.actor
        if self.phase == "end":
            return []
        if self.phase == "buy":
            return (["buy", "auction"] if player.cash >= BOARD[player.pos].price else ["auction"])
        if self.phase == "auction":
            return ["bid", "pass"]
        if self.phase == "reply":
            choices = ["accept", "reject"]
            buyer = self.players[self.trade["from"]]
            if not self.trade.get("countered") and buyer.cash > self.trade["price"]:
                choices.append("counter")
            return choices
        choices = ["roll"]
        if player.jail:
            if player.cash >= 50:
                choices.append("bail")
            if player.tokens:
                choices.append("release")
        if self.developable(player):
            choices.append("build")
        if not self.traded and player.cash > 0 and self.sale_lots(player):
            choices.append("offer")
        if not self.traded and self.own_sale_lots(player) and any(
                p != player and not p.out and p.cash > 0 for p in self.players):
            choices.append("sell")
        return choices

    def _finish(self, reason):
        self.phase, self.end_type = "end", reason
        live = [p for p in self.players if not p.out]
        top = max(self.worth(p) for p in live)
        self.winner_ids = [p.id for p in live if self.worth(p) == top]
        self.log(EndLog())

    def _advance(self):
        self.auction = self.trade = None
        if sum(not p.out for p in self.players) == 1:
            self._finish("survival")
            return
        if self.doubles and not self.players[self.active].out:
            self.phase = "roll"
            return
        self.doubles = 0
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
            player.tokens.clear()
            for i, owner in enumerate(self.owners):
                if owner == player.id:
                    self.owners[i], self.levels[i] = -1, 0
            self.log(BankrupcyLog(player))

    def _jail(self, player):
        player.pos, player.jail, self.doubles = 10, 3, 0
        self.last_move["to"] = 10
        self.log(GoToJailLog(player))

    def _draw_card(self, player, deck, kind):
        held = any(kind in p.tokens for p in self.players)
        pool = [c for c in deck if not (held and c.get("token"))
                for _ in range(c.get("weight", 1))]
        card = pool[int(self.random("event") * len(pool))]
        self.last_card = {"kind": kind, **card}
        self.log(CardLog(player, kind, card))
        if card.get("jail"):
            self._jail(player)
        elif card.get("token"):
            player.tokens.append(kind)
        elif "each" in card:
            amount = card["each"]
            for other in self.players:
                if other != player and not other.out and not player.out:
                    if amount > 0:
                        self._pay(other, amount, player)
                    else:
                        self._pay(player, -amount, other)
        elif "repair" in card:
            cost = sum(n * rate for n, rate in zip(self.buildings(player.id), card["repair"]))
            self.log(RepairLog(player, cost))
            self._pay(player, cost)
        elif "gain" in card:
            if card["gain"] > 0:
                player.cash += card["gain"]
            else:
                self._pay(player, -card["gain"])
        else:
            if card.get("back"):
                target = player.pos - 3
            elif "move" in card:
                target = card["move"]
            else:
                stops = STATIONS if card.get("station") else UTILITIES
                target = next((i for i in stops if i > player.pos), stops[0])
            if target < player.pos and not card.get("back"):
                player.cash += 200
                self.log(StartCashLog(player, 200))
            player.pos = self.last_move["to"] = target
            return self._land(player, card)
        self._advance()

    def _roll(self, player):
        first = 1 + int(self.random("dice") * 6)
        second = 1 + int(self.random("dice") * 6)
        self.dice = [first, second]
        start = player.pos
        self.last_card = None
        self.last_move = {"from": start, "to": start, "id": player.id}
        if player.jail:
            player.jail -= 1
            if first == second:
                player.jail = 0
            elif player.jail:
                self.log(JailRollLog(player, first, second))
                return self._advance()
            else:
                self.log(JailPaymentLog(player, 50))
                self._pay(player, 50)
                if player.out:
                    return self._advance()
        else:
            self.doubles = self.doubles + 1 if first == second else 0
            if self.doubles == 3:
                self._jail(player)
                return self._advance()
        distance = sum(self.dice)
        player.pos = (start + distance) % len(BOARD)
        if start + distance >= len(BOARD):
            player.cash += 200
            self.log(StartCashLog(player, 200))
        self.last_move["to"] = player.pos
        self.log(MoveLog(player, first, second, BOARD[player.pos]))
        self._land(player)

    def _land(self, player, card=None):
        tile = BOARD[player.pos]
        if tile.kind in ("lot", "station", "utility"):
            owner = self.owners[player.pos]
            if owner < 0:
                self.phase = "buy"
                return
            if owner != player.id:
                cost = self.rent(player.pos)
                if card and card.get("station"):
                    cost *= 2
                if card and card.get("utility"):
                    roll = sum(1 + int(self.random("dice") * 6) for _ in range(2))
                    cost = roll * 10
                    self.log(RentRollLog(player, roll))
                self.log(RentPaymentLog(player, self.players[owner], cost))
                self._pay(player, cost, self.players[owner])
        elif tile.kind == "tax":
            self.log(TaxPaymentLog(player, tile.price))
            self._pay(player, tile.price)
        elif tile.kind == "chance":
            return self._draw_card(player, CHANCE_CARDS, "Шанс")
        elif tile.kind == "chest":
            return self._draw_card(player, CHEST_CARDS, "Общественная казна")
        elif tile.kind == "go_to_jail":
            self._jail(player)
        self._advance()

    def _acquire(self, player, lot, price):
        player.cash -= price
        self.owners[lot] = player.id
        self.log(PurchaseLog(player, BOARD[lot], price))

    def _next_bidder(self, start):
        a = self.auction
        for offset in range(len(self.players)):
            player = self.players[(start + offset) % len(self.players)]
            if (not a["dropped"][player.id] and player.id != a["leader"]
                    and not player.out and player.cash > a["bid"]):
                a["next"] = player.id
                return
        if a["leader"] >= 0:
            self._acquire(self.players[a["leader"]], a["lot"], a["bid"])
        else:
            self.log(UnsoldLotLog(BOARD[a["lot"]]))
        self._advance()

    def apply(self, action):
        if not isinstance(action, dict) or action.get("type") not in self.actions():
            return False
        kind = action["type"]
        player = self.actor
        lot = action.get("lot")
        if kind == "roll":
            self._roll(player)
        elif kind in ("bail", "release"):
            if kind == "bail":
                player.cash -= 50
            else:
                player.tokens.pop()
            player.jail = 0
            self.log(JailExitLog(player))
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
            self.log(BuildLog(player, BOARD[lot], self.levels[lot]))
        elif kind == "sell":
            buyer, price = action.get("buyer"), action.get("price")
            if (type(lot) is not int or lot not in self.own_sale_lots(player)
                    or type(buyer) is not int or not 0 <= buyer < len(self.players)
                    or buyer == player.id or self.players[buyer].out
                    or type(price) is not int or not 1 <= price <= self.players[buyer].cash):
                return False
            # Цена продавца уже определена. Как при встречной цене, отвечает покупатель.
            self.trade = {"from": buyer, "to": player.id, "lot": lot, "price": price, "countered": True}
            self.phase, self.traded = "reply", True
            self.log(SellLog(player, self.players[buyer], BOARD[lot], price))
        elif kind == "offer":
            price = action.get("price")
            if (type(lot) is not int or lot not in self.sale_lots(player)
                    or type(price) is not int or not 1 <= price <= player.cash):
                return False
            self.trade = {"from": player.id, "to": self.owners[lot], "lot": lot, "price": price}
            self.phase, self.traded = "reply", True
            self.log(OfferLog(player, BOARD[lot], price))
        elif kind == "counter":
            deal = self.trade
            price = action.get("price")
            if type(price) is not int or not deal["price"] < price <= self.players[deal["from"]].cash:
                return False
            deal.update(price=price, countered=True)
            self.log(CounterOfferLog(player, price))
        elif kind in ("accept", "reject"):
            deal = self.trade
            if kind == "accept":
                self.players[deal["to"]].cash += deal["price"]
                self._acquire(self.players[deal["from"]], deal["lot"], deal["price"])
            else:
                self.log(RejectOfferLog(player))
            self.phase, self.trade = "roll", None
        elif kind == "auction":
            self.auction = dict(lot=player.pos, bid=0, leader=-1, next=0,
                                dropped=[p.out for p in self.players])
            self.phase = "auction"
            self.log(AuctionLog(player, BOARD[player.pos]))
            self._next_bidder(player.id + 1)
        elif kind in ("bid", "pass"):
            a = self.auction
            if kind == "bid":
                amount = action.get("amount", a["bid"] + 10)
                if type(amount) is not int or not a["bid"] < amount <= player.cash:
                    return False
                a["bid"], a["leader"] = amount, player.id
                self.log(BidLog(player, amount))
            else:
                self.log(AuctionPassLog(player))
                a["dropped"][player.id] = True
            self._next_bidder(player.id + 1)
        return True
