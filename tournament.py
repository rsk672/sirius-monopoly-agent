"""Локальный сервер игры. Первый запуск и сборка интерфейса описаны в README.md."""
import argparse
import json
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from bots.bots import BOTS, bot_step, make_bot
from engine import BOARD, START_CASH, Game

parser = argparse.ArgumentParser()
parser.add_argument("bot_style", type=str)
parser.add_argument("bot_count", type=int)
parser.add_argument("bot_json_params", type=str)
# parser.add_argument("seed", type=int)
parser.add_argument("round_count", type=int)
args = parser.parse_args()
params = json.loads(args.bot_json_params)

class GameStats:
    rounds = 0
    winners = []

stats = [GameStats() for i in range(args.round_count)]

for round in range(args.round_count):
    game = Game([
        BOTS[args.bot_style]["bot_class"](
            id=i, name=f"bot {i}", kind=f"bot {i}",
            cash=START_CASH, pos=0, out=False,
            jail=0, tokens=[], **params
        ) for i in range(args.bot_count)
    ])

    while True:
        action = game.actor.choose_action(game)
        if not game.apply(action):
            stats[round].winners = game.winner_ids
            stats[round].rounds = game.round
            break

print(f'stats for {args.round_count} games:')
for stat in stats:
    print(f'  {stat.rounds} rounds, {stat.winners.__repr__()} won')
