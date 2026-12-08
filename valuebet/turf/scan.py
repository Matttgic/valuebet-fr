"""Scan quotidien des courses PMU produisant `web/data/turf.json` (conforme à DATA_CONTRACT.md)."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from . import backtest as bt
from . import model as tm
from .pmu_client import PmuClient, Race, _today_paris


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _kelly_units(prob: float, odds: float, fraction: float = 0.125, cap: float = 1.0) -> float:
    """Kelly très prudent (1/8 Kelly, plafonné à 1 unité) adapté à la forte variance hippique."""
    if odds <= 1.0 or not 0 < prob < 1:
        return 0.0
    f = (prob * odds - 1.0) / (odds - 1.0)
    if f <= 0:
        return 0.0
    return round(min(f * fraction * 20.0, cap), 2)


def _select_race_pick(
    race: Race,
    probs_map: dict[int, float],
    mkt_map: dict[int, float],
    *,
    min_edge: float,
    min_steam: float,
    min_odds: float,
    max_odds: float,
) -> tuple[int, str] | None:
    """Sélectionne au plus 1 partant par course :
      1. Priorité absolue : EV nette >= min_edge (véritable value bet brute)
      2. Sinon : signal « Modèle + Steam » (p > q et baisse de cote >= min_steam dans 2,5–10)
      3. Sinon (avant les baisses tardives) : meilleur avantage modèle relatif (p/q >= 1,04 dans 2–12)
    """
    pr = race.priced_runners
    if len(pr) < 4:
        return None

    best_ev_num: int | None = None
    best_ev = min_edge
    for r in pr:
        o = r.odds_live or 0.0
        p = probs_map.get(r.num, 0.0)
        ev = p * o - 1.0
        if min_odds <= o <= max_odds and ev >= best_ev:
            best_ev = ev
            best_ev_num = r.num
    if best_ev_num is not None:
        return best_ev_num, "value"

    best_steam: tuple[float, int] | None = None
    for r in pr:
        o = r.odds_live or 0.0
        p = probs_map.get(r.num, 0.0)
        q = mkt_map.get(r.num, 0.0)
        if not (2.5 <= o <= 10.0) or p <= q or not r.odds_ref or r.odds_ref <= 1.0:
            continue
        steam = r.odds_ref / o
        if steam >= min_steam:
            sc = steam * (p / max(q, 1e-9))
            if best_steam is None or sc > best_steam[0]:
                best_steam = (sc, r.num)
    if best_steam is not None:
        return best_steam[1], "steam_model"

    best_rel: tuple[float, int] | None = None
    for r in pr:
        o = r.odds_live or 0.0
        p = probs_map.get(r.num, 0.0)
        q = mkt_map.get(r.num, 0.0)
        if not (2.0 <= o <= 12.0) or q <= 0:
            continue
        rel = p / q - 1.0
        if rel >= 0.04 and (best_rel is None or rel > best_rel[0]):
            best_rel = (rel, r.num)
    if best_rel is not None:
        return best_rel[1], "relative_model"

    return None


def build_turf_payload(
    day: date,
    races: list[Race],
    params: tm.TurfModelParams,
    backtest_data: dict[str, Any] | None,
    *,
    min_edge: float = 0.08,
    min_steam: float = 1.25,
    min_odds: float = 1.5,
    max_odds: float = 25.0,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Assemble le JSON exact spécifié dans `docs/DATA_CONTRACT.md` section 3."""
    now = now or datetime.now(timezone.utc)
    bt_roi = (backtest_data or {}).get("roi")
    experimental = bt_roi is None or bt_roi <= 0 or (backtest_data or {}).get("z_score", 0) < 1.65

    open_picks: list[dict[str, Any]] = []
    done_picks: list[dict[str, Any]] = []
    out_races: list[dict[str, Any]] = []

    for race in races:
        pr = race.priced_runners
        probs_map: dict[int, float] = {}
        mkt_map: dict[int, float] = {}
        if len(pr) >= 2:
            probs = tm.predict_probs(pr, params)
            qs = tm.normalized_implied(pr)
            probs_map = {r.num: p for r, p in zip(pr, probs)}
            mkt_map = {r.num: q for r, q in zip(pr, qs)}

        picked = _select_race_pick(
            race,
            probs_map,
            mkt_map,
            min_edge=min_edge,
            min_steam=min_steam,
            min_odds=min_odds,
            max_odds=max_odds,
        )
        pick_num, signal_type = picked if picked is not None else (None, "")

        win_nums = set(race.winners) or {r.num for r in pr if r.finish == 1}
        runners_out = []
        for r in race.active_runners:
            p = probs_map.get(r.num)
            q = mkt_map.get(r.num)
            ev = (p * r.odds_live - 1.0) if (p is not None and r.odds_live) else None
            is_pick = r.num == pick_num
            runners_out.append({
                "num": r.num,
                "name": r.name,
                "odds_ref": r.odds_ref,
                "odds_live": r.odds_live,
                "model_prob": round(p, 5) if p is not None else None,
                "ev": round(ev, 4) if ev is not None else None,
                "pick": is_pick,
                "finish": r.finish,
            })
            if is_pick and p is not None and r.odds_live:
                rel_edge = (p / q - 1.0) if (q and q > 0) else 0.0
                steam_ratio = (r.odds_ref / r.odds_live) if (r.odds_ref and r.odds_ref > 1.0) else 1.0
                drift = ""
                if steam_ratio >= 1.12:
                    drift = f"steam {r.odds_ref:.1f} → {r.odds_live:.1f} (×{steam_ratio:.2f}), "
                elif steam_ratio <= 0.88:
                    drift = f"hausse {r.odds_ref:.1f} → {r.odds_live:.1f}, "
                prefix = "Expérimental (backtest OOS non rentable) : " if experimental else ""
                sig_lbl = {
                    "value": "EV nette positive",
                    "steam_model": "Modèle + Steam",
                    "relative_model": "Sur-proba modèle",
                }.get(signal_type, "Signal")
                reason = (
                    f"{prefix}{sig_lbl} · {drift}modèle {p*100:.1f} % vs marché {(q or 0)*100:.1f} % "
                    f"(avantage relatif {rel_edge*100:+.1f} %, EV nette {ev*100:+.1f} % après prélèvement PMU)."
                )
                result = None
                profit = None
                if race.status == "done" and win_nums:
                    won = r.num in win_nums
                    result = "won" if won else "lost"
                    nw = max(1, len(win_nums))
                    profit = round((r.odds_live / nw) - 1.0, 2) if won else -1.0

                stake = 0.0 if (experimental or (bt_roi is not None and bt_roi <= 0) or (ev or 0) <= 0) else _kelly_units(p, r.odds_live)
                card = {
                    "race_id": race.race_id,
                    "hippodrome": race.hippodrome,
                    "start": _iso(race.start),
                    "status": race.status,
                    "signal_type": signal_type,
                    "num": r.num,
                    "name": r.name,
                    "odds_ref": r.odds_ref,
                    "odds_live": r.odds_live,
                    "model_prob": round(p, 5),
                    "fair_odds": round(1.0 / p, 2),
                    "rel_edge": round(rel_edge, 4),
                    "ev": round(ev, 4),
                    "stake_units": stake,
                    "experimental": experimental,
                    "result": result,
                    "profit": profit,
                    "reason": reason,
                }
                if race.status == "open":
                    open_picks.append(card)
                else:
                    done_picks.append(card)

        out_races.append({
            "race_id": race.race_id,
            "hippodrome": race.hippodrome,
            "label": race.label,
            "start": _iso(race.start),
            "discipline": race.discipline,
            "distance": race.distance,
            "n_runners": len(race.active_runners),
            "status": race.status,
            "runners": runners_out,
        })

    # Priorité aux courses encore ouvertes ; en soirée (toutes courses terminées), affiche les signaux simulés du jour avec leurs résultats !
    rank_key = lambda x: (0 if x["signal_type"] == "value" else 1 if x["signal_type"] == "steam_model" else 2, -x["ev"], -x["rel_edge"])
    open_picks.sort(key=rank_key)
    done_picks.sort(key=rank_key)
    picks = open_picks[:12] if open_picks else done_picks[:12]

    takeout = (backtest_data or {}).get("avg_takeout", 0.16)
    today_done = [p for p in done_picks if p.get("profit") is not None]
    today_sim = {
        "n_signals": len(today_done),
        "wins": sum(1 for p in today_done if p["result"] == "won"),
        "profit": round(sum(p["profit"] for p in today_done), 2),
    }

    return {
        "schema": 1,
        "generated_at": _iso(now),
        "date": day.isoformat(),
        "model": {
            "name": "fl-bias-logit",
            "version": params.version,
            "alpha": params.alpha,
            "beta": params.beta,
            "gamma": params.gamma,
            "takeout_simple_gagnant": takeout,
            "notes": (
                f"Logit conditionnel calibré sur {params.n_races} courses PMU "
                f"(α={params.alpha:.3f} biais favori-outsider, β={params.beta:+.3f} mouvement de cote, "
                f"γ={params.gamma:+.3f} forme). Stratégie simulée : Modèle + Steam (0u en réel tant que ROI OOS ≤ 0)."
            ),
        },
        "today_simulation": today_sim,
        "picks": picks,
        "races": out_races,
        "backtest": backtest_data or {
            "period": "", "n_races": 0, "n_bets": 0, "roi": 0.0, "hit_rate": 0.0,
            "avg_odds": 0.0, "max_drawdown": 0.0, "by_odds_bucket": [], "equity": [],
            "verdict": "Backtest non encore exécuté.",
        },
    }


def run_scan(
    date_str: str | None = None,
    out_path: str | Path = "web/data/turf.json",
    *,
    params_path: Path = bt.DEFAULT_PARAMS_PATH,
    backtest_path: Path = bt.DEFAULT_BACKTEST_PATH,
    cache_dir: str | Path = ".cache/pmu",
    client: PmuClient | None = None,
) -> dict[str, Any]:
    """Scanne les courses PMU d'une date (`today` ou `YYYY-MM-DD`) et écrit `turf.json`."""
    if not date_str or date_str == "today":
        day = _today_paris()
    else:
        day = date.fromisoformat(date_str)

    params = tm.TurfModelParams.load(params_path) if params_path.exists() else tm.TurfModelParams()
    bt_data = json.loads(backtest_path.read_text(encoding="utf-8")) if backtest_path.exists() else None
    client = client or PmuClient(cache_dir=cache_dir)
    races = client.fetch_day_races(day, only_finished=False, max_workers=5)
    payload = build_turf_payload(day, races, params, bt_data)

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(out)
    return payload
