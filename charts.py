"""Диаграммы по результатам турнира.

Модуль строит 8 PNG-файлов в папке турнира. matplotlib импортируется
только при вызове build_charts, поэтому сам турнир работает и без него.
"""
from pathlib import Path

CHARTS = [
    "01_wins.png",
    "02_auction_wins.png",
    "03_trade_success.png",
    "04_jail_turns.png",
    "05_builds_per_turn.png",
    "06_bankruptcies.png",
    "07_buys.png",
    "08_rent_per_turn.png",
]
COLORS = ["#2f6fdb", "#e07b39", "#2a9d8f", "#8e5bd8"]
FOOTER_COLOR = "#666666"
GRID_COLOR = "#d9d9d9"


def aggregate(games):
    """Суммирует сырые счётчики игроков по всем партиям турнира."""
    totals = {}
    games_played = 0
    for game in games:
        games_played += 1
        for bot in game.bots:
            row = totals.setdefault(bot.name, {
                "games": 0, "wins": 0, "draws": 0, "bankruptcies": 0,
                "turns_played": 0, "jail_turns": 0,
                "buy_opportunities": 0, "buys": 0,
                "auctions_total": 0, "auctions_won": 0, "auctions_with_bid": 0,
                "trade_attempts": 0, "trade_successes": 0,
                "build_actions": 0, "rent_received": 0, "rent_paid": 0,
            })
            row["games"] += 1
            row["wins"] += bot.outcome == "winner"
            row["draws"] += bot.outcome == "draw"
            row["bankruptcies"] += bot.outcome == "bankrupt"
            for field in ("turns_played", "jail_turns", "buy_opportunities", "buys",
                          "auctions_total", "auctions_won", "auctions_with_bid",
                          "trade_attempts", "trade_successes", "build_actions",
                          "rent_received", "rent_paid"):
                row[field] += getattr(bot, field)
    ordered = sorted(totals.items(), key=lambda item: (
        -(item[1]["wins"] / item[1]["games"]), item[0]))
    return ordered, games_played


def build_charts(games, out_dir):
    """Строит 8 диаграмм по завершённым партиям и возвращает пути к файлам."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter

    games = list(games)
    if not games:
        raise ValueError("Нет партий для построения диаграмм.")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    tournament_name = out_dir.resolve().name

    plt.rcParams.update({
        "font.family": "DejaVu Sans",
        "axes.unicode_minus": False,
        "figure.facecolor": "white",
        "axes.facecolor": "white",
    })

    ordered, total_games = aggregate(games)
    names = [name for name, _ in ordered]
    data = [row for _, row in ordered]
    saved = []

    def pct(numerator, denominator):
        return numerator / denominator if denominator else None

    def new_chart(title, subtitle, ylabel):
        fig, ax = plt.subplots(figsize=(10, 6.4))
        ax.set_title(title, fontsize=17, fontweight="bold", pad=30)
        ax.text(0.5, 1.015, subtitle, transform=ax.transAxes, ha="center",
                va="bottom", fontsize=10, color="#444444")
        ax.set_ylabel(ylabel, fontsize=11)
        ax.set_xticks(range(len(names)))
        ax.set_xticklabels(names, fontsize=12)
        ax.grid(axis="y", color=GRID_COLOR, linewidth=0.8)
        ax.set_axisbelow(True)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        return fig, ax

    def draw_bars(ax, values):
        for i, value in enumerate(values):
            ax.bar(i, value if value is not None else 0, width=0.58,
                   color=COLORS[i % len(COLORS)], edgecolor="white", linewidth=0.8)

    def bar_labels(ax, values, labels, *, percent=False):
        finite = [v for v in values if v is not None]
        low = min(finite + [0])
        high = max(finite + [0])
        if percent:
            ax.set_ylim(0, min(120, max(10, high * 1.38)))
        else:
            span = high - low or abs(high) or 1
            if low >= 0:
                ax.set_ylim(0, high + span * 0.32 if high else 1)
            else:
                ax.set_ylim(low - span * 0.42, high + span * 0.30)
        for i, (value, label) in enumerate(zip(values, labels)):
            if value is None:
                ax.text(i, 0, label, ha="center", va="bottom",
                        fontsize=11, color="#333333")
                continue
            above = value >= 0
            ax.annotate(label, xy=(i, value), xytext=(0, 7 if above else -7),
                        textcoords="offset points", ha="center",
                        va="bottom" if above else "top", fontsize=10.5,
                        linespacing=1.25, color="#222222")

    def finish(fig, ax, filename):
        ax.margins(x=0.18)
        fig.text(0.01, 0.012,
                 f"Турнир «{tournament_name}» · {total_games} партий · # — количество",
                 fontsize=8.5, color=FOOTER_COLOR)
        fig.tight_layout(rect=(0, 0.04, 1, 1))
        path = out_dir / filename
        fig.savefig(path, dpi=150)
        plt.close(fig)
        saved.append(path)

    # 1. Количество побед.
    values = [row["wins"] for row in data]
    labels = [f"{row['wins']}\nиз {row['games']} партий\n({row['wins'] / row['games']:.1%})"
              for row in data]
    fig, ax = new_chart("Количество побед",
                        "Сколько партий каждый бот выиграл (первое место)",
                        "Побед, #")
    draw_bars(ax, values)
    bar_labels(ax, values, labels)
    finish(fig, ax, "01_wins.png")

    # 2. Победы на аукционах / Аукционы.
    values = [pct(row["auctions_won"], row["auctions_total"]) for row in data]
    values = [None if value is None else value * 100 for value in values]
    labels = [
        "—" if value is None else
        f"{row['auctions_won']} / {row['auctions_total']}\n· {value:.1f}%"
        for row, value in zip(data, values)
    ]
    fig, ax = new_chart("Победы на аукционах / Аукционы",
                        "Над столбцом: выигранные аукционы / все аукционы партий · доля, %",
                        "Доля выигранных аукционов, %")
    draw_bars(ax, values)
    bar_labels(ax, values, labels, percent=True)
    finish(fig, ax, "02_auction_wins.png")

    # 3. Успешные сделки / Сделки.
    values = [pct(row["trade_successes"], row["trade_attempts"]) for row in data]
    values = [None if value is None else value * 100 for value in values]
    labels = [
        "—" if value is None else
        f"{row['trade_successes']} / {row['trade_attempts']}\n· {value:.1f}%"
        for row, value in zip(data, values)
    ]
    fig, ax = new_chart("Успешные сделки / Сделки",
                        "Над столбцом: успешные сделки / попытки сделок · доля, %",
                        "Доля успешных сделок, %")
    draw_bars(ax, values)
    bar_labels(ax, values, labels, percent=True)
    finish(fig, ax, "03_trade_success.png")

    # 4. Ходы в тюрьме.
    values = [row["jail_turns"] for row in data]
    labels = [
        f"{row['jail_turns']} ходов\nиз {row['turns_played']} ходов\n"
        f"({row['jail_turns'] / row['turns_played']:.1%})"
        if row["turns_played"] else "—"
        for row in data
    ]
    fig, ax = new_chart("Ходы в тюрьме",
                        "Ходы, которые бот начал, находясь в тюрьме",
                        "Ходов в тюрьме, #")
    draw_bars(ax, values)
    bar_labels(ax, values, labels)
    finish(fig, ax, "04_jail_turns.png")

    # 5. Постройки / Ходы.
    values = [pct(row["build_actions"], row["turns_played"]) for row in data]
    labels = [
        "—" if value is None else
        f"{row['build_actions']} / {row['turns_played']}\n· {value:.3f} постр./ход"
        for row, value in zip(data, values)
    ]
    fig, ax = new_chart("Постройки / Ходы",
                        "Над столбцом: действия постройки / все ходы бота · построек на ход",
                        "Построек на ход")
    draw_bars(ax, values)
    bar_labels(ax, values, labels)
    finish(fig, ax, "05_builds_per_turn.png")

    # 6. Количество банкротств.
    values = [row["bankruptcies"] for row in data]
    labels = [f"{row['bankruptcies']} из {row['games']}\n"
              f"({row['bankruptcies'] / row['games']:.1%})" for row in data]
    fig, ax = new_chart("Количество банкротств",
                        "Сколько партий бот закончил банкротом",
                        "Банкротств, #")
    draw_bars(ax, values)
    bar_labels(ax, values, labels)
    finish(fig, ax, "06_bankruptcies.png")

    # 7. Покупки / Возможности покупки.
    values = [pct(row["buys"], row["buy_opportunities"]) for row in data]
    values = [None if value is None else value * 100 for value in values]
    labels = [
        "—" if value is None else
        f"{row['buys']} / {row['buy_opportunities']}\n· {value:.1f}%"
        for row, value in zip(data, values)
    ]
    fig, ax = new_chart("Покупки / Возможности покупки",
                        "Над столбцом: совершённые покупки / доступные предложения купить · доля, %",
                        "Доля реализованных покупок, %")
    draw_bars(ax, values)
    bar_labels(ax, values, labels, percent=True)
    finish(fig, ax, "07_buys.png")

    # 8. Рента / Ходы.
    values = [pct(row["rent_received"] - row["rent_paid"], row["turns_played"])
              for row in data]
    labels = [
        "—" if value is None else
        f"получено {row['rent_received']:,} − уплачено {row['rent_paid']:,}\n"
        f"= {row['rent_received'] - row['rent_paid']:+,} $ / {row['turns_played']:,} ходов\n"
        f"· {value:+.2f} $/ход".replace(",", " ")
        for row, value in zip(data, values)
    ]
    fig, ax = new_chart("Рента / Ходы",
                        "Чистая рента: (полученная − уплаченная) / все ходы бота",
                        "Чистая рента, $/ход")
    draw_bars(ax, values)
    ax.axhline(0, color="#333333", linewidth=1.0)
    bar_labels(ax, values, labels)
    ax.yaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value:g}"))
    finish(fig, ax, "08_rent_per_turn.png")

    return saved
