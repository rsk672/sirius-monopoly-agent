from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine import Player, Tile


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