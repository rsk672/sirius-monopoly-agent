"""Открытые предложения и последствия передачи участка. Решения остаются у модели."""

from engine import BOARD, GROUPS, STATIONS, UTILITIES
from bots.llm.economy import network_change
from bots.llm.state import completes_street, first_house_budget


def _check_lot(lot):
    if (type(lot) is not int or not 0 <= lot < len(BOARD)
            or BOARD[lot].kind not in ("lot", "station", "utility")):
        raise ValueError("Нужен номер участка, станции или коммунального предприятия.")


def _bucket(r):
    kind = BOARD[r["lot"]].kind
    if kind == "lot":
        kind = "last_plot" if r["last"] else "other_plot"
    return kind + ("_mortgaged" if r["mortgaged"] else "")


def get_opponent_profile(s, player_id):
    """Что игрок делал в роли продавца и покупателя в сравнимых условиях."""
    if (not 0 <= player_id < len(s["players"]) or player_id == s["me"]
            or s["players"][player_id]["out"]):
        raise ValueError("Укажи номер активного соперника.")
    p = s["players"][player_id]
    result = dict(player=player_id, cash=p["cash"], capital=p["capital"], responses={}, recent=[])
    # Разделяем собственную заявку игрока и его реакцию на чужую заявку.
    for r in sorted(s.get("_samples", ()), key=lambda row: -row["id"]):
        if player_id not in (r["seller"], r["buyer"]):
            continue
        if r["actor"] == player_id:
            group = r["role"] + "_" + _bucket(r)
            counts = result["responses"].setdefault(group, dict(accept=0, reject=0, counter=0))
            counts[r["reply"]] += 1
        if len(result["recent"]) < 5:
            result["recent"].append({k: r[k] for k in ("round", "lot", "buyer", "seller",
                                                       "price", "actor", "reply", "counter")})
    return result


def past_interest(s, lot):
    """Последняя собственная заявка каждого покупателя. Сделка могла уже потерять смысл."""
    owner = s["owners"][lot]
    latest = {}
    for r in s.get("_samples", ()):
        buyer = r["buyer"]
        if (r["lot"] != lot or r["role"] != "seller" or buyer in (owner, s["me"])
                or s["players"][buyer]["out"]):
            continue
        if buyer not in latest or r["id"] > latest[buyer]["id"]:
            latest[buyer] = r
    return [dict(lot=lot, buyer=buyer, seller=r["seller"], round=r["round"], bid=r["price"],
                 reply=r["reply"], counter=r["counter"])
            for buyer, r in latest.items() if r["reply"] != "accept"]


def analyze_market(s, lot):
    """Возможные владельцы и изменения ренты. Указанные бюджеты не означают согласия."""
    _check_lot(lot)
    owner = s["owners"][lot]
    tile = BOARD[lot]
    group = GROUPS.get(tile.group, ())
    pledged = s["mortgaged"][lot]
    result = dict(lot=lot, owner=owner, nominal=tile.price, mortgaged=pledged,
                  blocked_by_buildings=any(s["levels"][i] for i in group),
                  past_bids=past_interest(s, lot), candidates=[])
    for p in s["players"]:
        player = p["id"]
        if p["out"] or player == owner:
            continue
        row = dict(player=player, cash=p["cash"], budget=p["cash"] - (tile.interest if pledged else 0))
        if lot in STATIONS or lot in UTILITIES:
            change = network_change(s, lot, player)
            row.update(rate_after=change["buyer"]["after"]["per_hit"],
                       one_each_gain=change["buyer"]["delta_one_each"])
            if owner >= 0:
                result["owner_one_each_change"] = change["seller"]["delta_one_each"]
        else:
            row["missing_after"] = [i for i in group if i != lot and s["owners"][i] != player]
            complete = completes_street(s, player, lot)
            if not result["blocked_by_buildings"]:
                row["rent_here_after"] = 0 if pledged else tile.base * (2 if complete else 1)
            if complete:
                row["houses_in_bank"] = s["stock"]["houses"]
                row["budget_after_reserving_first_house"] = p["cash"] - first_house_budget(s, lot, 0)
                row["rent_with_first_house"] = tile.rents[1]
        result["candidates"].append(row)
    return result
