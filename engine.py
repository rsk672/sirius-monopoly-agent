"""Правила классической учебной версии «Монополии».

Один вызов ``game.apply(action)`` — одно решение игрока. Партия хранит объекты
игроков от первого решения до завершения игры.
"""
from dataclasses import dataclass, field

from pathlib import Path
import tomllib

from logs import (
    AuctionLog, AuctionPassLog, BankruptcyLog, BidLog, BuildLog, CardLog, CashLog,
    CounterOfferLog, EndLog, JailExitLog, JailPaymentLog,
    JailRollLog, Log, MortgageRentLog, MoveLog, OfferLog, PurchaseLog, RejectOfferLog,
    RentPaymentLog, RentRollLog, RepairLog, SellLog, StartCashLog,
    TaxPaymentLog, UnsoldLotLog,
)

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
TRADE_LIMIT = conf["config"].get("trade_limit", 1)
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
    mortgage: int = 0

    @property
    def interest(self):
        # Все балансы в игре целочисленные.
        return (self.mortgage + 9) // 10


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
                          mortgage=tile.get("mortgage", 0),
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
    kind: str = "human"
    cash: int = START_CASH
    pos: int = 0
    out: bool = False
    jail: int = 0  # Осталось попыток выбросить дубль
    tokens: list = field(default_factory=list)
    last_roll: list = field(default_factory=list)


def random_streams(seed):
    return dict(dice=seed & UINT32, event=(seed ^ 123451) & UINT32)


class Game:
    def __init__(self, players, seed=42, record=True, logger=None):
        if not 2 <= len(players) <= 4:
            raise ValueError("За столом должно быть от 2 до 4 участников.")
        if any(p.id != seat for seat, p in enumerate(players)):
            raise ValueError("Номер игрока должен совпадать с его местом за столом.")
        if type(seed) is not int or not 0 <= seed <= UINT32:
            raise ValueError("Seed должен быть целым числом от 0 до 4294967295.")
        self.players = players
        self.bankruptcies = {}  # id → причина, в порядке выбытия
        self.bankruptcy_details = {}  # id → раунд и недостающая сумма
        self.doubles = 0
        self.seed = seed
        self.rng = random_streams(seed)
        self.owners = [-1] * len(BOARD)
        self.levels = [0] * len(BOARD)
        self.mortgaged = [False] * len(BOARD)
        self.debts = []
        self.active = 0
        self.round = 1
        self.phase = "roll"
        self.built = False
        self.trade_count = 0
        self.trade_history = []  # public, bounded negotiation history, also in tournaments
        self.trade_replies = []  # Ответы с контекстом на момент сделки.
        self.quote_id = 0
        self.auction_sales = []
        self.dice = self.last_move = self.auction = self.trade = None
        self.last_card = None
        self.winner_ids = []
        self.end_type = None
        self.record = record
        self.events = []
        self.event_count = 0
        self.logger = logger
        self.sent_trades = {}

    def random(self, stream):
        # Решения стратегии не сдвигают броски кубиков и выбор карточек.
        if stream == "bot":
            return self.actor.rng.random()
        n = self.rng[stream] = (self.rng[stream] + 0x6D2B79F5) & UINT32
        t = ((n ^ (n >> 15)) * (n | 1)) & UINT32
        t ^= (t + (t ^ (t >> 7)) * (t | 61)) & UINT32
        return (t ^ (t >> 14)) / (UINT32 + 1)

    @property
    def actor(self):
        if self.phase == "debt":
            return self.players[self.debts[0]["payer"]]
        if self.phase == "transfer":
            return self.players[self.trade["from"]]
        if self.phase == "auction":
            return self.players[self.auction["next"]]
        if self.phase == "reply":
            return self.players[self.trade["from"] if self.trade.get("countered") else self.trade["to"]]
        return self.players[self.active]

    def log(self, entry: Log):
        if self.logger:
            self.logger(entry)
        if self.record:
            # Снимок для интерфейса. В нём нет ссылок на живых игроков.
            player = getattr(entry, "player", None)
            self.event_count += 1
            self.events.insert(0, dict(seq=self.event_count, round=self.round, text=str(entry), kind=entry.category,
                                       id=player.id if player else self.active))
            del self.events[200:]

    def _group_complete(self, owner, group):
        return group >= 0 and all(self.owners[i] == owner for i in GROUPS[group])

    def rent(self, i):
        tile = BOARD[i]
        owner = self.owners[i]
        if owner < 0 or self.mortgaged[i]:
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
                if self.mortgaged[index]:
                    capital -= tile.mortgage + tile.interest
        return capital

    def buildings(self, owner=None):
        levels = [level for i, level in enumerate(self.levels)
                  if owner is None or self.owners[i] == owner]
        return sum(n for n in levels if n < 5), levels.count(5)

    def stock(self):
        houses, hotels = self.buildings()
        return dict(houses=32 - houses, hotels=12 - hotels)

    def developable(self, player):
        if self.phase != "roll":
            return []
        return [i for i in self.build_sites(player) if player.cash >= BOARD[i].build]

    def build_sites(self, player):
        """Где правила застройки и запас банка позволяют строить, без учёта фазы и денег."""
        stock = self.stock()
        result = []
        for i, tile in enumerate(BOARD):
            if (tile.kind == "lot" and self._group_complete(player.id, tile.group)
                    and not any(self.mortgaged[j] for j in GROUPS[tile.group])
                    and self.levels[i] < 5):
                levels = [self.levels[j] for j in GROUPS[tile.group]]
                if self.levels[i] == min(levels) and stock["hotels" if self.levels[i] == 4 else "houses"]:
                    result.append(i)
        return result

    def bank_options(self):
        """Для каждого действия банка возвращаем номера доступных объектов и суммы."""
        options = dict(mortgage={}, redeem={}, sell_building={}, sell_group={})
        if self.phase not in ("roll", "buy", "debt", "transfer"):
            return options
        player = self.actor
        houses = self.stock()["houses"]
        for i, tile in enumerate(BOARD):
            if self.owners[i] != player.id:
                continue
            if self.phase == "transfer" and i != self.trade["lot"]:
                continue
            if self.mortgaged[i]:
                price = tile.mortgage + tile.interest
                if self.phase in ("roll", "transfer") and player.cash >= price:
                    options["redeem"][i] = price
                continue
            group = GROUPS.get(tile.group, ())
            highest = max((self.levels[j] for j in group), default=0)
            if not highest and tile.mortgage:
                options["mortgage"][i] = tile.mortgage
            elif highest and self.levels[i] == highest:
                if highest == 5 and houses < 4:
                    # Отель нельзя разменять. Продажа всего района освобождает постройки.
                    options["sell_group"][i] = sum(self.levels[j] * (BOARD[j].build // 2) for j in group)
                else:
                    options["sell_building"][i] = tile.build // 2
        return options

    def _bank_action(self, kind, lot):
        offers = self.bank_options()[kind]
        if type(lot) is not int or lot not in offers:
            return False
        player, tile, amount = self.actor, BOARD[lot], offers[lot]
        if kind == "redeem":
            self.mortgaged[lot] = False
            self._pay(player, amount, reason=f"снятие залога · {tile.name}")
            if self.phase == "transfer":
                self.phase, self.trade = "roll", None
            return True
        if kind == "mortgage":
            self.mortgaged[lot] = True
            label = "залог"
        elif kind == "sell_group":
            for i in GROUPS[tile.group]:
                self.levels[i] = 0
            label = "продажа всех построек района"
        else:
            label = "продажа отеля" if self.levels[lot] == 5 else "продажа дома"
            self.levels[lot] -= 1
        player.cash += amount
        self.log(CashLog(player, f"Банк → {player.name} · {amount} $ · {label} · {tile.name}"))
        if self.phase == "debt":
            self._advance()
        return True

    def trade_limit(self, buyer, lot):
        return buyer.cash - (BOARD[lot].interest if self.mortgaged[lot] else 0)

    def trade_blocked(self, seller, lot, price, kind="offer", buyer=None):
        key = (seller, lot) if kind == "offer" else (seller, lot, buyer)
        previous = self.sent_trades.get(key)
        if previous is None:
            return False
        # Покупка: цену можно только поднимать. Продажа: только снижать.
        return price <= previous if kind == "offer" else price >= previous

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
        bank = [kind for kind, lots in self.bank_options().items() if lots]
        if self.phase == "debt":
            return bank
        if self.phase == "transfer":
            return bank + ["keep_mortgage"]
        if self.phase == "buy":
            return (["buy", "auction"] if player.cash >= BOARD[player.pos].price else ["auction"]) + bank
        if self.phase == "auction":
            return ["bid", "pass"]
        if self.phase == "reply":
            choices = ["accept", "reject"]
            buyer = self.players[self.trade["from"]]
            if not self.trade.get("countered") and self.trade_limit(buyer, self.trade["lot"]) > self.trade["price"]:
                choices.append("counter")
            return choices
        choices = ["roll"] + bank
        if player.jail:
            if player.cash >= 50:
                choices.append("bail")
            if player.tokens:
                choices.append("release")
        if self.developable(player):
            choices.append("build")
        if self.trade_count < TRADE_LIMIT and player.cash > 0 and self.sale_lots(player):
            choices.append("offer")
        if self.trade_count < TRADE_LIMIT and self.own_sale_lots(player) and any(
                p != player and not p.out and p.cash > 0 for p in self.players):
            choices.append("sell")
        return choices

    def _finish(self, reason):
        self.phase, self.end_type = "end", reason
        live = [p for p in self.players if not p.out]
        top = max(self.worth(p) for p in live)
        self.winner_ids = [p.id for p in live if self.worth(p) == top]
        self.log(EndLog(reason, [self.players[i].name for i in self.winner_ids]))

    def _advance(self):
        # Карта может назначить несколько платежей разным игрокам.
        while self.debts:
            debt = self.debts[0]
            payer = self.players[debt["payer"]]
            if payer.out:
                self.debts.pop(0)
                continue
            if payer.cash < debt["amount"]:
                self.phase = "debt"
                if any(self.bank_options().values()):
                    return
            self.debts.pop(0)
            target = debt["recipient"]
            recipient = self.players[target] if target is not None else None
            self._transfer(payer, debt["amount"], recipient, debt["reason"],
                           rent=debt.get("rent", False))
            if debt["move_after"] and not payer.out:
                self.phase = "roll"
                return self._move(payer)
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
        self.built = False
        self.trade_count = 0
        self.sent_trades.clear()

    def _pay(self, player, amount, recipient=None, *, reason, move_after=False, rent=False):
        if self.debts or player.cash < amount:
            self.debts.append(dict(payer=player.id, amount=amount, reason=reason,
                                   recipient=recipient.id if recipient else None, move_after=move_after,
                                   rent=rent))
            return
        self._transfer(player, amount, recipient, reason, rent=rent)

    def _transfer(self, player, amount, recipient, reason, *, rent=False):
        paid = min(player.cash, amount)
        player.cash -= paid
        if recipient is not None:
            recipient.cash += paid
        target = recipient.name if recipient else "Банк"
        self.log(CashLog(player, f"{player.name} → {target} · {paid} $ · {reason}"))
        # Аренду логируем здесь, а не при попадании на клетку: при банкротстве
        # игрок может отдать меньше начисленной суммы.
        if rent and recipient is not None:
            self.log(RentPaymentLog(player, recipient, paid))
        if paid < amount:
            player.out = True
            self.bankruptcies[player.id] = reason
            self.bankruptcy_details[player.id] = (self.round, amount - paid)
            player.tokens.clear()
            for i, owner in enumerate(self.owners):
                if owner == player.id:
                    self.owners[i], self.levels[i], self.mortgaged[i] = -1, 0, False
            self.log(BankruptcyLog(player, reason, amount - paid))

    def _relocate(self, player, target, reason):
        start = player.pos
        player.pos = self.last_move["to"] = target
        self.log(MoveLog(player, start, target, BOARD[target], reason))

    def _jail(self, player, reason="Отправление в тюрьму"):
        player.jail, self.doubles = 3, 0
        self._relocate(player, 10, reason)

    def _draw_card(self, player, deck, kind):
        held = any(kind in p.tokens for p in self.players)
        pool = [c for c in deck if not (held and c.get("token"))
                for _ in range(c.get("weight", 1))]
        card = pool[int(self.random("event") * len(pool))]
        self.last_card = {"kind": kind, **card}
        self.log(CardLog(player, kind, card))
        if card.get("jail"):
            self._jail(player, f"{kind} · в тюрьму")
        elif card.get("token"):
            player.tokens.append(kind)
        elif "each" in card:
            amount = card["each"]
            for other in self.players:
                if other != player and not other.out and not player.out:
                    if amount > 0:
                        self._pay(other, amount, player, reason=kind)
                    else:
                        self._pay(player, -amount, other, reason=kind)
        elif "repair" in card:
            cost = sum(n * rate for n, rate in zip(self.buildings(player.id), card["repair"]))
            self.log(RepairLog(player, cost))
            self._pay(player, cost, reason="ремонт")
        elif "gain" in card:
            reason = card["title"].split(" (", 1)[0]
            if card["gain"] > 0:
                player.cash += card["gain"]
                self.log(CashLog(player, f'Банк → {player.name} · {card["gain"]} $ · {reason}'))
            else:
                self._pay(player, -card["gain"], reason=reason)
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
            self._relocate(player, target, f"Карточка «{kind}»")
            return self._land(player, card)
        self._advance()

    def _roll(self, player):
        first = 1 + int(self.random("dice") * 6)
        second = 1 + int(self.random("dice") * 6)
        self.dice = player.last_roll = [first, second]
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
                self._pay(player, 50, reason="выход из тюрьмы", move_after=True)
                if self.debts:
                    return self._advance()
        else:
            self.doubles = self.doubles + 1 if first == second else 0
            if self.doubles == 3:
                self._jail(player, f"{first} + {second} · третий дубль, в тюрьму")
                return self._advance()
        self._move(player)

    def _move(self, player):
        start = player.pos
        first, second = self.dice
        distance = sum(self.dice)
        if start + distance >= len(BOARD):
            player.cash += 200
            self.log(StartCashLog(player, 200))
        self._relocate(player, (start + distance) % len(BOARD), f"{first} + {second}")
        self._land(player)

    def _land(self, player, card=None):
        tile = BOARD[player.pos]
        if tile.kind in ("lot", "station", "utility"):
            owner = self.owners[player.pos]
            if owner < 0:
                self.phase = "buy"
                return
            if self.mortgaged[player.pos]:
                self.log(MortgageRentLog(player, tile))
            elif owner != player.id:
                cost = self.rent(player.pos)
                if card and card.get("station"):
                    cost *= 2
                if card and card.get("utility"):
                    roll = sum(1 + int(self.random("dice") * 6) for _ in range(2))
                    cost = roll * 10
                    self.log(RentRollLog(player, roll))
                self._pay(player, cost, self.players[owner], reason=f"аренда · {tile.name}", rent=True)
        elif tile.kind == "tax":
            self.log(TaxPaymentLog(player, tile.price))
            self._pay(player, tile.price, reason=tile.name)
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
            self.auction_sales.append(dict(round=self.round, buyer=a["leader"], lot=a["lot"], price=a["bid"]))
            del self.auction_sales[:-40]
            self._acquire(self.players[a["leader"]], a["lot"], a["bid"])
        else:
            self.log(UnsoldLotLog(BOARD[a["lot"]]))
        self._advance()

    def _record_trade(self, kind, deal):
        # Владельцы меняются только после записи accept. У counter две роли:
        # ответ на старую цену и новое предложение покупателю.
        if kind in ("accept", "reject", "counter") and self.trade_history:
            quote = self.trade_history[-1]
            lot = quote["lot"]
            group = GROUPS.get(BOARD[lot].group, ())
            last = bool(group) and all(self.owners[i] == quote["buyer"] for i in group if i != lot)
            role = "seller" if quote["type"] == "offer" else "buyer"
            self.trade_replies.append(dict(
                id=self.quote_id, round=self.round, lot=lot, buyer=quote["buyer"], seller=quote["seller"],
                role=role, actor=quote[role], last=last, mortgaged=self.mortgaged[lot],
                price=quote["price"], reply=kind, counter=deal["price"] if kind == "counter" else None,
            ))
            del self.trade_replies[:-100]
        if kind in ("offer", "sell", "counter"):
            self.quote_id += 1
        self.trade_history.append({"round": self.round, "type": kind, "buyer": deal["from"],
                                   "seller": deal["to"], "lot": deal["lot"], "price": deal["price"]})
        if len(self.trade_history) > 100:
            del self.trade_history[:-100]

    def apply(self, action):
        if not isinstance(action, dict) or action.get("type") not in self.actions():
            return False
        kind = action["type"]
        player = self.actor
        lot = action.get("lot")
        if kind == "roll":
            self._roll(player)
        elif kind in ("mortgage", "redeem", "sell_building", "sell_group"):
            return self._bank_action(kind, lot)
        elif kind == "keep_mortgage":
            tile = BOARD[self.trade["lot"]]
            self._pay(player, tile.interest, reason=f"проценты по залогу · {tile.name}")
            self.phase, self.trade = "roll", None
        elif kind in ("bail", "release"):
            if kind == "bail":
                self._pay(player, 50, reason="выход из тюрьмы")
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
                    or type(price) is not int or not 1 <= price <= self.trade_limit(self.players[buyer], lot)):
                return False
            if self.trade_blocked(player.id, lot, price, "sell", buyer):
                return False
            self.sent_trades[(player.id, lot, buyer)] = price
            # Цена продавца уже определена. Как при встречной цене, отвечает покупатель.
            self.trade = {"from": buyer, "to": player.id, "lot": lot, "price": price, "countered": True}
            self.phase = "reply"
            self.trade_count += 1
            self._record_trade(kind, self.trade)
            self.log(SellLog(player, self.players[buyer], BOARD[lot], price))
        elif kind == "offer":
            price = action.get("price")
            if (type(lot) is not int or lot not in self.sale_lots(player)
                    or type(price) is not int or not 1 <= price <= self.trade_limit(player, lot)):
                return False
            if self.trade_blocked(self.owners[lot], lot, price):
                return False
            self.sent_trades[(self.owners[lot], lot)] = price
            self.trade = {"from": player.id, "to": self.owners[lot], "lot": lot, "price": price}
            self.phase = "reply"
            self.trade_count += 1
            self._record_trade(kind, self.trade)
            self.log(OfferLog(player, BOARD[lot], price))
        elif kind == "counter":
            deal = self.trade
            price = action.get("price")
            limit = self.trade_limit(self.players[deal["from"]], deal["lot"])
            if type(price) is not int or not deal["price"] < price <= limit:
                return False
            deal.update(price=price, countered=True)
            self._record_trade(kind, deal)
            self.log(CounterOfferLog(player, price))
        elif kind in ("accept", "reject"):
            deal = self.trade
            self._record_trade(kind, deal)
            if kind == "accept":
                self.players[deal["to"]].cash += deal["price"]
                self._acquire(self.players[deal["from"]], deal["lot"], deal["price"])
                if self.mortgaged[deal["lot"]]:
                    self.phase = "transfer"
                    return True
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
