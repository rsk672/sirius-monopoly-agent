"""Локальный сервер игры. Первый запуск и сборка интерфейса описаны в README.md."""
import argparse
from dataclasses import dataclass
from enum import Enum
import math
from random import randint
import tomllib

from bots.bots import BOTS
from engine import START_CASH, UINT32, Game

parser = argparse.ArgumentParser()
parser.add_argument("file", type=str)
args = parser.parse_args()

with open(args.file, "rb") as f:
    conf = tomllib.load(f)["config"]

round_count = conf["round_count"]

@dataclass
class BotConfig:
    bot_class: type
    config: dict

    def create(self, i):
        return self.bot_class(
            id=i, name=f"bot {i}", kind=f"bot {i}",
            cash=START_CASH, pos=0, out=False,
            jail=0, tokens=[], **self.config
        )

bots = [BotConfig(BOTS[entry["class"]]["bot_class"], entry["config"]) for entry in conf["bots"]]

class Outcome(Enum):
    BANKRUPT = 0
    LESS = 1
    WINNER = 2
class BotStats:
    outcome: Outcome = Outcome.LESS
    place = 0
    money = 0
    action_count = 0
class GameStats:
    rounds = 0
    winner = -1
    bots = []

    def __init__(self) -> None:
        self.bots = [BotStats() for i in range(len(bots))]

stats = [GameStats() for i in range(round_count)]

log_handler = print if conf.get("log_round_events", False) else lambda v: None
verbose = print if conf.get("verbose_log", False) else lambda v: None

for round in range(round_count):
    seed = randint(1, UINT32 >> 4)
    verbose(f'starting round with seed {seed}')
    game = Game([bot.create(i) for i, bot in enumerate(bots)], seed, logger=log_handler)

    while True:
        stats[round].bots[game.active].action_count += 1
        action = game.actor.choose_action(game)
        if not game.apply(action):
            for i in range(len(bots)):
                stats[round].bots[i].outcome = Outcome.BANKRUPT if game.players[i].cash == 0 else Outcome.LESS
                stats[round].bots[i].money = game.players[i].cash
            srt = stats[round].bots
            srt.sort(key=lambda v: v.money, reverse=True)
            for i, bot in enumerate(srt):
                bot.place = i
            for winner in game.winner_ids:
                stats[round].bots[winner].outcome = Outcome.WINNER
            break

print(f'stats for {round_count} games:\n')
for game in stats:
    print('name', 'outcome', 'place', 'money', 'actions', sep='\t')
    for i, player in enumerate(game.bots):
        print(f'bot {i}', player.outcome.name[:7], player.place, player.money, player.action_count, sep='\t')
    print('\n')


print('Final stats:\n')
outcome_counts = [[0, 0, 0] for i in range(len(bots))]
for stat in stats:
    for i, bot in enumerate(stat.bots):
        outcome_counts[i][bot.outcome.value] += 1

print('name', 'bankrup', 'less', 'winner', sep='\t')
for i in range(len(bots)):
    print(f'bot {i}', outcome_counts[i][0], outcome_counts[i][1], outcome_counts[i][2], sep='\t')
print('\n')