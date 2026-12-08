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


def build_turf_payload(
    day: date,
    races: list[Race],
    params: tm.TurfModelParams,
    backtest_data: dict[str, Any] | None,
    *,
    min_edge: float = 0.08,
    min_odds: float = 1.5,
    max_odds: float = 25.0,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Assemble le JSON exact spécifié dans `docs/DATA_CONTRACT.md` section 3."""
    now = now or datetime.now(timezone.utc)
    bt_roi = (backtest_data or {}).get("roi")
    experimental = bt_roi is None or bt_roi <= 0 or (backtest_data or {}).get("z_score", 0) < 1.65

    picks: list[dict[str, Any]] = []
    out_races: list[dict[str, Any]] = []

    for race in races:
        pr = race.priced_runners
        probs_map: dict[int, float] = {}
        if len(pr) >= 2:
            probs = tm.predict_probs(pr, params)
            probs_map = {r.num: p for r, p in zip(pr, probs)}

        best_ev_num: int | None = None
        best_ev = min_edge
        if race.status == "open" and len(pr) >= 4:
            for r in pr:
                o = r.odds_live or 0.0
                p = probs_map.get(r.num, 0.0)
                ev = p * o - 1.0
                if min_odds <= o <= max_odds and ev >= best_ev:
                    best_ev = ev
                    best_ev_num = r.num

        runners_out = []
        for r in race.active_runners:
            p = probs_map.get(r.num)
            ev = (p * r.odds_live - 1.0) if (p is not None and r.odds_live) else None
            is_pick = r.num == best_ev_num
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
                drift = ""
                if r.odds_ref and r.odds_ref > 1:
                    ratio = r.odds_ref / r.odds_live
                    if ratio > 1.12:
                        drift = f"baisse de cote ({r.odds_ref:.1f} → {r.odds_live:.1f}), "
                    elif ratio < 0.88:
                        drift = f"hausse de cote ({r.odds_ref:.1f} → {r.odds_live:.1f}), "
                prefix = "Expérimental (backtest OOS non rentable) : " if experimental else ""
                reason = (
                    f"{prefix}{drift}proba modèle {p*100:.1f} % (juste {1/p:.2f}) vs cote live {r.odds_live:.1f} "
                    f"(EV {ev*100:+.1f} %, cote finale non garantie au mutuel)."
                )
                picks.append({
                    "race_id": race.race_id,
                    "hippodrome": race.hippodrome,
                    "start": _iso(race.start),
                    "num": r.num,
                    "name": r.name,
                    "odds_ref": r.odds_ref,
                    "odds_live": r.odds_live,
                    "model_prob": round(p, 5),
                    "fair_odds": round(1.0 / p, 2),
                    "ev": round(ev, 4),
                    "stake_units": 0.0 if (bt_roi is not None and bt_roi <= 0) else _kelly_units(p, r.odds_live),
                    "experimental": experimental,
                    "reason": reason,
                })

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

    picks.sort(key=lambda x: -x["ev"])
    takeout = (backtest_data or {}).get("avg_takeout", 0.16)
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
                f"γ={params.gamma:+.3f} forme). Pari mutuel : la cote finale n'est connue qu'au départ."
            ),
        },
        "picks": picks[:20],
        "races": out_races,
        "backtest": backtest_data or {
            "period": "", "n_races": 0, "n_bets": 0, "roi": 0.0, "hit_rate": 0.0,
            "avg_odds": 0.0, "max_drawdown": 0.0, "by_odds_bucket": [],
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
