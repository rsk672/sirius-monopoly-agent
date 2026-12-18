from dataclasses import dataclass, field

@dataclass
class Player:
    id: int
    name: str
    style: str = "simple"
    kind: str = "bot"
    cash: int = 0
    pos: int = 0
    out: bool = False
    bot_params: dict = field(default_factory=dict)