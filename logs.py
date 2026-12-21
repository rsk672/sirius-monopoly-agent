from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine import Player, Tile


class Log:
    # Тип события нужен интерфейсу для строки «Последняя операция».
    category = "game"


@dataclass
class ReserveLog(Log):
    category = "reserve"
    player: Player
    strategy: str
    reserve: int
    source: str

    def __str__(self) -> str:
        return f"{self.player.name} · {self.strategy} · базовый резерв {self.reserve} $ · {self.source}"


@dataclass
class CashLog(Log):
    category = "cash"
    player: Player
    text: str

    def __str__(self) -> str:
        return self.text


@dataclass
class MortgageRentLog(Log):
    player: Player
    lot: Tile

    def __str__(self) -> str:
        return f"«{self.lot.name}» в залоге. Ренты нет."


@dataclass
class EndLog(Log):
    category = "end"
    reason: str
    winners: list[str]

    def __str__(self) -> str:
        result = "Ничья" if len(self.winners) > 1 else "Первое место"
        end = "по капиталу" if self.reason == "capital" else "остался один игрок"
        return f"Партия завершена · {end} · {result} · {', '.join(self.winners)}"


@dataclass
class BankruptcyLog(Log):
    category = "bankruptcy"
    player: Player
    reason: str
    shortfall: int

    def __str__(self) -> str:
        return f"{self.player.name} · банкротство · {self.reason} · не хватило {self.shortfall} $."


@dataclass
class RepairLog(Log):
    player: Player
    cost: int

    def __str__(self) -> str:
        return f"Стоимость ремонта - {self.cost}."


@dataclass
class StartCashLog(Log):
    category = "cash"
    player: Player
    amount: int

    def __str__(self) -> str:
        return f"{self.player.name} · +{self.amount} $ за старт."


@dataclass
class JailRollLog(Log):
    category = "move"
    player: Player
    first: int
    second: int

    def __str__(self) -> str:
        return f"{self.player.name} · {self.first} + {self.second} · пропуск хода в тюрьме."


@dataclass
class JailPaymentLog(Log):
    player: Player
    amount: int

    def __str__(self) -> str:
        return f"{self.player.name} · плата за выход из тюрьмы {self.amount} $."


@dataclass
class JailExitLog(Log):
    player: Player

    def __str__(self) -> str:
        return f"{self.player.name} · выход из тюрьмы."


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
        return f"{self.player.name} · аренда {self.cost} $ в пользу игрока «{self.to.name}»."


@dataclass
class TaxPaymentLog(Log):
    player: Player
    cost: int

    def __str__(self) -> str:
        return f"{self.player.name} · начислен налог {self.cost} $."


@dataclass
class PurchaseLog(Log):
    category = "buy"
    player: Player
    lot: Tile
    cost: int

    def __str__(self) -> str:
        return f"{self.player.name} · покупка «{self.lot.name}» за {self.cost} $."


@dataclass
class UnsoldLotLog(Log):
    lot: Tile

    def __str__(self) -> str:
        return f"Для \"{self.lot.name}\" не нашлось покупателей."


@dataclass
class BuildLog(Log):
    category = "build"
    player: Player
    lot: Tile
    new_levels: int

    def __str__(self) -> str:
        return f"{self.player.name} · постройка {'отель' if self.new_levels == 5 else 'дом ' + str(self.new_levels)} на \"{self.lot.name}\"."


@dataclass
class SellLog(Log):
    player: Player
    to: Player
    lot: Tile
    price: int

    def __str__(self) -> str:
        return f"{self.player.name} → {self.to.name} · предложение продать «{self.lot.name}» за {self.price} $."


@dataclass
class CardLog(Log):
    player: Player
    kind: str
    card: dict

    def __str__(self) -> str:
        return f"{self.kind}: {self.card['title']}."


@dataclass
class MoveLog(Log):
    category = "move"
    player: Player
    start: int
    end: int
    tile: Tile
    reason: str

    def __str__(self) -> str:
        return f"{self.player.name} · {self.reason} · {self.start} → {self.end} ({self.tile.name})."


@dataclass
class OfferLog(Log):
    player: Player
    lot: Tile
    price: int

    def __str__(self) -> str:
        return f"{self.player.name} · предложение купить «{self.lot.name}» за {self.price} $."


@dataclass
class CounterOfferLog(Log):
    player: Player
    price: int

    def __str__(self) -> str:
        return f"{self.player.name} · встречная цена {self.price} $."


@dataclass
class RejectOfferLog(Log):
    player: Player

    def __str__(self) -> str:
        return f"{self.player.name} · отказ от сделки."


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
        return f"{self.player.name} · ставка {self.amount} $."


@dataclass
class AuctionPassLog(Log):
    player: Player

    def __str__(self) -> str:
        return f"{self.player.name} · пас."
