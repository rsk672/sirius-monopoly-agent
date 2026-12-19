from dataclasses import dataclass, field
from engine import Game

@dataclass
class Player:
    id: int
    name: str
    kind: str = "bot"
    cash: int = 0
    pos: int = 0
    out: bool = False
    jail: int = 0  # Осталось попыток выбросить дубль
    tokens: list = field(default_factory=list)