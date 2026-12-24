"""Итоги обычной партии и турнира. Статистика не зависит от длины истории ходов."""

from time import strftime

from bots.llm.diagnostics import log
from bots.llm.llm_bot import LLMBot
from bots.strategy_agent import StrategyAgent


def outcome(game, player):
    if player.out:
        return "bankrupt"
    if player.id not in game.winner_ids:
        return "lower_capital"
    return "winner" if len(game.winner_ids) == 1 else "draw"


def result_text(game, player):
    if player.out:
        number, missing = game.bankruptcy_details[player.id]
        reason = game.bankruptcies[player.id]
        return f"Банкротство в раунде {number} · {reason} · не хватило {missing} $"
    if game.phase != "end":
        return None
    status = outcome(game, player)
    capital = game.worth(player)
    if status == "lower_capital":
        top = game.worth(game.players[game.winner_ids[0]])
        return f"Поражение по капиталу · {capital} $ против {top} $ · отставание {top - capital} $"
    if status == "draw":
        return f"Ничья · разделил первое место · капитал {capital} $"
    reason = "по капиталу" if game.end_type == "capital" else "остался один игрок"
    return f"Победа · {reason} · капитал {capital} $"


def llm_stats(game, player):
    strategy = getattr(player, "strategy", None)
    if isinstance(strategy, StrategyAgent):
        return dict(requests=strategy.client.calls, errors=strategy.errors,
                    model_decisions=strategy.model_decisions,
                    local_decisions=strategy.actions - strategy.model_decisions,
                    tool_calls=0, fallback_count=strategy.errors,
                    budget_exhaustions=strategy.budget_exhaustions,
                    result=result_text(game, player))
    if not isinstance(strategy, LLMBot):
        return None
    return dict(requests=strategy.requests_used, errors=strategy.failed_requests,
                model_decisions=strategy.model_decisions, local_decisions=strategy.local_decisions,
                tool_calls=strategy.tool_calls, fallback_count=strategy.fallback_count,
                budget_exhaustions=strategy.budget_exhaustions,
                result=result_text(game, player))


def announce_end(game, entry, game_id=None):
    """Вызывается только при событии окончания, в том числе после хода человека."""
    number = "" if game_id is None else f" №{game_id + 1}"
    print(f"{strftime('%H:%M:%S')} [GAME]{number} · {entry} · "
          f"раунд {game.round} · seed {game.seed}", flush=True)
    for player in game.players:
        stats = llm_stats(game, player)
        if stats is not None:
            log.info("Итог партии%s · игрок %d · %s · запросов %d · с ошибкой %d · LLM %d · локальных %d · tools %d · fallback %d · лимит %d · %s",
                     number, player.id, player.name, stats["requests"], stats["errors"],
                     stats["model_decisions"], stats["local_decisions"], stats["tool_calls"],
                     stats["fallback_count"], stats["budget_exhaustions"], stats["result"])
