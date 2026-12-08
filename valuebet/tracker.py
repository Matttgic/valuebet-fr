"""Suivi automatique des alertes : CLV (closing line value) et résultat (paper trading).

La CLV est LE juge de paix du value betting : si la cote prise bat régulièrement la cote juste de
clôture de Pinnacle, la stratégie est gagnante à long terme, même pendant une série perdante.
Le résultat réel (gagné/perdu) ne devient significatif qu'après plusieurs centaines de paris.
"""

from __future__ import annotations

import math
import statistics
from datetime import datetime

from .engine import FairLine
from .models import Opportunity, iso, parse_ts

FINAL = ("won", "lost", "void", "half_won", "half_lost")


def track(tracked: dict[str, dict], opp: Opportunity, line: str, now: datetime) -> bool:
    """Enregistre une opportunité (à la première détection). Renvoie True si nouvelle."""
    if opp.id in tracked:
        return False
    tracked[opp.id] = {
        "id": opp.id,
        "alerted_at": iso(now),
        "event_id": opp.event_id,
        "sport_key": opp.sport_key,
        "sport_group": opp.sport_group,
        "sport_title": opp.sport_title,
        "home": opp.home,
        "away": opp.away,
        "commence_time": iso(opp.commence_time),
        "market": opp.market,
        "line": line,
        "point": opp.point,
        "selection": opp.selection,
        "market_label": opp.market_label,
        "selection_label": opp.selection_label,
        "bookmaker": opp.bookmaker,
        "bookmaker_title": opp.bookmaker_title,
        "odds": opp.odds,
        "fair_prob": opp.fair_prob,
        "ev": opp.ev,
        "kelly": opp.kelly,
        "grade": opp.grade,
        "closing_fair_prob": None,
        "closing_at": None,
        "result": "pending",
        "profit": None,
    }
    return True


def update_closing(tracked: dict[str, dict], fair_lines: dict[tuple[str, str, str], FairLine], method: str,
                   now: datetime) -> int:
    """Met à jour la dernière cote juste connue avant le coup d'envoi (= cote de clôture)."""
    n = 0
    for rec in tracked.values():
        start = parse_ts(rec["commence_time"])
        if start is None or now >= start:
            continue
        fair = fair_lines.get((rec["event_id"], rec["market"], rec["line"]))
        if fair is None or rec["selection"] not in fair.selections:
            continue
        rec["closing_fair_prob"] = fair.prob(rec["selection"], method)
        rec["closing_at"] = iso(now)
        n += 1
    return n


def _profit(result: str, odds: float) -> float:
    return {
        "won": odds - 1.0,
        "lost": -1.0,
        "void": 0.0,
        "half_won": (odds - 1.0) / 2.0,
        "half_lost": -0.5,
    }[result]


def _spread_result(margin_with_point: float) -> str:
    if margin_with_point > 0:
        return "won"
    if margin_with_point < 0:
        return "lost"
    return "void"


def settle_outcome(market: str, selection: str, point: float | None, home: str, away: str,
                   scores: dict[str, float], three_way: bool = False) -> str | None:
    """Résultat d'une sélection à partir du score final. None si non réglable."""
    if home not in scores or away not in scores:
        return None
    hs, as_ = scores[home], scores[away]
    if market == "h2h":
        if selection == "Draw":
            return "won" if hs == as_ else "lost"
        if selection not in (home, away):
            return None
        if hs == as_:
            # En 1N2 une équipe perd sur un nul ; un marché à 2 issues fini à égalité est remboursé.
            return "lost" if three_way else "void"
        winner = home if hs > as_ else away
        return "won" if selection == winner else "lost"
    if market == "totals" and point is not None:
        total = hs + as_
        if selection == "Over":
            return _spread_result(total - point)
        if selection == "Under":
            return _spread_result(point - total)
        return None
    if market == "spreads" and point is not None:
        mine, other = (hs, as_) if selection == home else (as_, hs) if selection == away else (None, None)
        if mine is None:
            return None
        # Handicaps asiatiques « quart » (ex. -0.25) : moitié de mise sur chaque ligne voisine.
        if abs(point * 4 - round(point * 4)) < 1e-9 and round(point * 4) % 2 != 0:
            r1 = _spread_result(mine + point - 0.25 - other)
            r2 = _spread_result(mine + point + 0.25 - other)
            pair = {r1, r2}
            if pair == {"won"}:
                return "won"
            if pair == {"lost"}:
                return "lost"
            if pair == {"won", "void"}:
                return "half_won"
            if pair == {"lost", "void"}:
                return "half_lost"
            return "void"
        return _spread_result(mine + point - other)
    return None


def apply_scores(tracked: dict[str, dict], score_events: list[dict]) -> int:
    """Règle les paris suivis grâce à la réponse de `/scores`. Renvoie le nombre réglés."""
    by_id = {s.get("id"): s for s in score_events if s.get("completed")}
    n = 0
    for rec in tracked.values():
        if rec["result"] != "pending":
            continue
        s = by_id.get(rec["event_id"])
        if not s or not s.get("scores"):
            continue
        try:
            scores = {x["name"]: float(x["score"]) for x in s["scores"]}
        except (KeyError, TypeError, ValueError):
            continue
        res = settle_outcome(rec["market"], rec["selection"], rec.get("point"), rec["home"], rec["away"], scores,
                             three_way=rec.get("market_label") == "1N2")
        if res is None:
            continue
        rec["result"] = res
        rec["profit"] = round(_profit(res, rec["odds"]), 4)
        n += 1
    return n


def apply_matched_scores(tracked: dict[str, dict], finished_scores: list) -> int:
    """Règle les paris suivis en mode direct en appariant les scores ESPN par équipes + horaire."""
    from datetime import timedelta

    from .sources import matcher

    if not finished_scores:
        return 0
    max_diff = timedelta(hours=6)
    n = 0
    for rec in tracked.values():
        if rec.get("result") != "pending":
            continue
        start = parse_ts(rec.get("commence_time"))
        if start is None:
            continue
        prefix = str(rec.get("sport_key", "")).split("_", 1)[0]
        best = None
        for sc in finished_scores:
            if sc.sport_prefix != prefix:
                continue
            if abs(sc.commence_time - start) > max_diff:
                continue
            s_same = min(
                matcher.team_similarity(rec["home"], sc.home, prefix),
                matcher.team_similarity(rec["away"], sc.away, prefix),
            )
            s_swap = min(
                matcher.team_similarity(rec["home"], sc.away, prefix),
                matcher.team_similarity(rec["away"], sc.home, prefix),
            )
            if s_same >= s_swap and s_same >= 0.80:
                cand = (s_same, sc, False)
            elif s_swap > s_same and s_swap >= 0.88:
                cand = (s_swap, sc, True)
            else:
                continue
            if best is None or cand[0] > best[0]:
                best = cand
        if best is None:
            continue
        _, sc, swapped = best
        hs, as_ = (sc.away_score, sc.home_score) if swapped else (sc.home_score, sc.away_score)
        scores = {rec["home"]: hs, rec["away"]: as_}
        res = settle_outcome(
            rec["market"],
            rec["selection"],
            rec.get("point"),
            rec["home"],
            rec["away"],
            scores,
            three_way=rec.get("market_label") == "1N2",
        )
        if res is None:
            continue
        rec["result"] = res
        rec["profit"] = round(_profit(res, rec["odds"]), 4)
        n += 1
    return n


def sports_to_settle(tracked: dict[str, dict], now: datetime, min_hours_after: float = 3.0,
                     max_days: float = 3.0) -> set[str]:
    """Sports avec des paris en attente dont le match est (probablement) terminé et encore
    récupérable via `/scores?daysFrom=3`."""
    out = set()
    for rec in tracked.values():
        if rec["result"] != "pending":
            continue
        start = parse_ts(rec["commence_time"])
        if start is None:
            continue
        age_h = (now - start).total_seconds() / 3600
        if min_hours_after <= age_h <= max_days * 24:
            out.add(rec["sport_key"])
    return out


def expire_stale(tracked: dict[str, dict], now: datetime, max_days: float = 4.0) -> int:
    """Les paris jamais réglés (hors fenêtre /scores) passent en « void » pour ne pas fausser les stats."""
    n = 0
    for rec in tracked.values():
        start = parse_ts(rec["commence_time"])
        if rec["result"] == "pending" and start and (now - start).total_seconds() > max_days * 86400:
            rec["result"] = "void"
            rec["profit"] = 0.0
            rec["unsettled"] = True
            n += 1
    return n


def prune(tracked: dict[str, dict], keep: int = 2000) -> None:
    if len(tracked) <= keep:
        return
    for k in sorted(tracked, key=lambda k: tracked[k]["alerted_at"])[: len(tracked) - keep]:
        del tracked[k]


def clv_of(rec: dict) -> float | None:
    p = rec.get("closing_fair_prob")
    if not p:
        return None
    return rec["odds"] * p - 1.0


def _group(recs: list[dict], key: str, title_key: str | None = None) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for r in recs:
        groups.setdefault(r[key], []).append(r)
    out = []
    for k, rs in groups.items():
        clvs = [c for c in (clv_of(r) for r in rs) if c is not None]
        settled = [r for r in rs if r["result"] in FINAL and r["result"] != "void"]
        stake = float(len(settled))
        out.append({
            "key": k,
            "title": rs[0].get(title_key, k) if title_key else k,
            "n": len(rs),
            "avg_clv": round(statistics.fmean(clvs), 5) if clvs else None,
            "roi": round(sum(r["profit"] for r in settled) / stake, 5) if stake else None,
        })
    return sorted(out, key=lambda d: -d["n"])


def performance(tracked: dict[str, dict], bankroll: float, now: datetime, max_bets: int = 300) -> dict:
    recs = sorted(tracked.values(), key=lambda r: r["alerted_at"])
    settled = [r for r in recs if r["result"] in FINAL]
    decided = [r for r in settled if r["result"] != "void"]
    clvs = [c for c in (clv_of(r) for r in recs) if c is not None]
    flat_profit = sum(r["profit"] for r in decided)
    kelly_profit = sum(r["profit"] * r.get("kelly", 0) * bankroll for r in decided)
    wins = sum(1 for r in decided if r["result"] in ("won", "half_won"))

    equity = []
    cum_flat = cum_exp = 0.0
    for r in sorted(settled, key=lambda r: r["commence_time"]):
        if r["result"] == "void":
            continue
        cum_flat += r["profit"]
        cum_exp += r["ev"]
        equity.append({"ts": r["commence_time"], "flat": round(cum_flat, 4), "expected": round(cum_exp, 4)})

    bets = []
    for r in reversed(recs[-max_bets:]):
        c = clv_of(r)
        cp = r.get("closing_fair_prob")
        bets.append({
            "id": r["id"],
            "alerted_at": r["alerted_at"],
            "commence_time": r["commence_time"],
            "sport_group": r["sport_group"],
            "sport_title": r["sport_title"],
            "event": f"{r['home']} – {r['away']}",
            "market_label": r["market_label"],
            "selection_label": r["selection_label"],
            "bookmaker": r["bookmaker"],
            "bookmaker_title": r["bookmaker_title"],
            "odds": r["odds"],
            "fair_odds": round(1 / r["fair_prob"], 3),
            "ev": round(r["ev"], 5),
            "closing_fair_odds": round(1 / cp, 3) if cp else None,
            "clv": round(c, 5) if c is not None else None,
            "result": r["result"],
            "profit": r["profit"],
        })

    return {
        "schema": 1,
        "generated_at": iso(now),
        "summary": {
            "n_alerts": len(recs),
            "n_settled": len(settled),
            "n_with_clv": len(clvs),
            "avg_clv": round(statistics.fmean(clvs), 5) if clvs else None,
            "pct_beat_close": round(sum(1 for c in clvs if c > 0) / len(clvs), 4) if clvs else None,
            "flat_profit": round(flat_profit, 3),
            "flat_roi": round(flat_profit / len(decided), 5) if decided else None,
            "kelly_profit": round(kelly_profit, 2),
            "expected_profit": round(sum(r["ev"] for r in decided), 3),
            "hit_rate": round(wins / len(decided), 4) if decided else None,
            "avg_odds": round(statistics.fmean(r["odds"] for r in recs), 3) if recs else None,
            # Écart-type du profit flat attendu : aide à juger si un résultat est de la chance.
            "luck_sd": round(math.sqrt(sum(r["odds"] - 1 for r in decided)), 3) if decided else None,
        },
        "by_bookmaker": _group(recs, "bookmaker", "bookmaker_title"),
        "by_sport": _group(recs, "sport_group"),
        "equity": equity,
        "bets": bets,
    }
