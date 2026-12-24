"""Воспроизвести партию и показать принятые сделки испытуемого бота."""

import argparse

from engine import BOARD

from .benchmark import CODES, make_game


def trace(seed, order, mode, limit):
    game = make_game(order, seed, limit, mode)
    for _ in range(80000):
        if game.phase == "end":
            winners = ", ".join(order[i] for i in game.winner_ids)
            print(f"Раунд {game.round}. Победители — {winners}. Завершение — {game.end_type}.")
            return
        action = game.actor.choose_action(game)
        if game.phase == "reply" and action["type"] == "accept":
            deal = game.trade
            seller = order[deal["to"]]
            buyer = order[deal["from"]]
            if "X" in (seller, buyer):
                tile = BOARD[deal["lot"]]
                print(
                    f"Раунд {game.round:>3}   {seller} → {buyer}   {tile.name}   {deal['price']} (номинал {tile.price})"
                )
        if not game.apply(action):
            raise ValueError(seed, order, action)
    raise RuntimeError("Превышен лимит действий")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--seed", type=int, default=42130000)
    cli.add_argument("--order", default="AMXB")
    cli.add_argument("--mode", choices="XYZA", default="X")
    cli.add_argument("--limit", type=int, choices=[100, 200], default=100)
    args = cli.parse_args()
    if args.order.count("X") != 1 or not set(args.order) <= CODES.keys():
        cli.error("Укажите строку из кодов участников с одним местом X")
    print("Порядок", args.order, "На месте X играет", CODES[args.mode])
    trace(args.seed, args.order, args.mode, args.limit)
