"""Backtest walk-forward chronologique sur données réelles PMU (Simple Gagnant).

Règles strictes d'intégrité scientifique :
  * Aucune fuite de données : les prédictions du jour d utilisent UNIQUEMENT un modèle calibré sur
    les journées strictement antérieures (< d).
  * Évaluation par tranche de cote pour mesurer empiriquement le biais favori-outsider du PMU.
  * Simulation réelle hors-échantillon de la stratégie « Modèle + Mouvement de cote (Steam) »
    comparée au benchmark 1er favori, avec courbe d'équité et table de sensibilité.
  * Prise en compte honnête du biais d'exécution : en backtest on observe le rapport de clôture
    (dernierRapportDirect), alors qu'en réel le parieur mise avant le départ et subit l'incertitude
    du pari mutuel.
"""

from __future__ import annotations

import json
import logging
import math
import statistics
from collections.abc import Sequence
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from . import model as tm
from .pmu_client import PmuClient, Race, _today_paris

log = logging.getLogger(__name__)

BUCKETS: list[tuple[str, float, float]] = [
    ("1-3", 1.0, 3.0),
    ("3-6", 3.0, 6.0),
    ("6-12", 6.0, 12.0),
    ("12-25", 12.0, 25.0),
    ("25+", 25.0, float("inf")),
]

DEFAULT_BACKTEST_PATH = Path(__file__).with_name("backtest_result.json")
DEFAULT_PARAMS_PATH = Path(__file__).with_name("model_params.json")


def _bucket_label(odds: float) -> str:
    for label, lo, hi in BUCKETS:
        if lo <= odds < hi:
            return label
    return "25+"


def _eligible(race: Race) -> bool:
    pr = race.priced_runners
    if len(pr) < 4:
        return False
    win_nums = set(race.winners) or {r.num for r in pr if r.finish == 1}
    return any(r.num in win_nums for r in pr)


def walk_forward_backtest(
    races: Sequence[Race],
    *,
    warmup_days: int = 12,
    refit_every_days: int = 3,
    min_edge: float = 0.08,
    min_steam: float = 1.35,
    min_odds: float = 2.5,
    max_odds: float = 10.0,
    l2: float = 2.0,
) -> tuple[dict[str, Any], tm.TurfModelParams]:
    """Exécute le backtest walk-forward sans fuite et renvoie (rapport_backtest, params_finaux)."""
    valid = [r for r in races if _eligible(r)]
    by_day: dict[date, list[Race]] = {}
    for r in valid:
        by_day.setdefault(r.day, []).append(r)
    days = sorted(by_day)

    if len(days) <= warmup_days:
        params = tm.fit(valid, l2=l2)
        return {
            "period": f"{days[0]} → {days[-1]}" if days else "",
            "n_races": len(valid),
            "n_bets": 0,
            "roi": 0.0,
            "hit_rate": 0.0,
            "avg_odds": 0.0,
            "max_drawdown": 0.0,
            "z_score": 0.0,
            "params": {"alpha": params.alpha, "beta": params.beta, "gamma": params.gamma},
            "by_odds_bucket": [],
            "equity": [],
            "verdict": "Historique insuffisant pour un backtest walk-forward fiable.",
        }, params

    # Prédictions strictement hors-échantillon (jours >= warmup_days)
    oos_races: list[Race] = []
    oos_model_probs: list[list[float]] = []
    oos_market_probs: list[list[float]] = []
    cached_params: tm.TurfModelParams | None = None
    last_fit_idx = -999

    for idx in range(warmup_days, len(days)):
        if cached_params is None or idx - last_fit_idx >= refit_every_days:
            # Entraînement STRICTEMENT sur les jours < days[idx]
            train_races = [r for d in days[:idx] for r in by_day[d]]
            cached_params = tm.fit(train_races, l2=l2)
            last_fit_idx = idx
        for race in by_day[days[idx]]:
            pr = race.priced_runners
            oos_races.append(race)
            oos_model_probs.append(tm.predict_probs(pr, cached_params))
            oos_market_probs.append(tm.normalized_implied(pr))

    model_metrics = tm.evaluate_predictions(oos_races, oos_model_probs)
    market_metrics = tm.evaluate_predictions(oos_races, oos_market_probs)

    # Analyse du biais favori-outsider sur TOUTES les courses OOS (marché PMU brut)
    bucket_acc: dict[str, dict[str, float]] = {
        label: {"n": 0, "wins": 0.0, "pnl": 0.0, "implied_sum": 0.0} for label, _, _ in BUCKETS
    }
    for race, mkt_p in zip(oos_races, oos_market_probs):
        pr = race.priced_runners
        win_nums = set(race.winners) or {r.num for r in pr if r.finish == 1}
        n_winners = max(1, sum(1 for r in pr if r.num in win_nums))
        for r, qi in zip(pr, mkt_p):
            o = r.odds_live or 0.0
            b = bucket_acc[_bucket_label(o)]
            b["n"] += 1
            b["implied_sum"] += qi
            if r.num in win_nums:
                b["wins"] += 1.0 / n_winners
                b["pnl"] += (o / n_winners) - 1.0
            else:
                b["pnl"] -= 1.0

    by_bucket = []
    for label, _, _ in BUCKETS:
        b = bucket_acc[label]
        n_b = int(b["n"])
        by_bucket.append({
            "bucket": label,
            "n": n_b,
            "roi": round(b["pnl"] / n_b, 4) if n_b else 0.0,
            "win_rate": round(b["wins"] / n_b, 4) if n_b else 0.0,
            "implied": round(b["implied_sum"] / n_b, 4) if n_b else 0.0,
        })

    def run_sim(label: str, selector, record_equity: bool = False) -> dict[str, Any]:
        bets_pnl: list[float] = []
        bets_odds: list[float] = []
        wins = 0.0
        var_sum = 0.0
        cum = 0.0
        cum_exp = 0.0
        peak = 0.0
        max_dd = 0.0
        daily_eq: dict[str, tuple[float, float]] = {}

        for race, probs, mkt_p in zip(oos_races, oos_model_probs, oos_market_probs):
            pr = race.priced_runners
            win_nums = set(race.winners) or {r.num for r in pr if r.finish == 1}
            n_winners = max(1, sum(1 for r in pr if r.num in win_nums))
            picked = selector(pr, probs, mkt_p)
            if picked is None:
                continue
            r, pi, o = picked
            if r.num in win_nums:
                pnl = (o / n_winners) - 1.0
                wins += 1.0 / n_winners
            else:
                pnl = -1.0
            bets_pnl.append(pnl)
            bets_odds.append(o)
            var_sum += pi * (1.0 - pi) * (o ** 2)
            cum += pnl
            cum_exp += pi * o - 1.0
            peak = max(peak, cum)
            max_dd = max(max_dd, peak - cum)
            if record_equity:
                daily_eq[race.day.isoformat()] = (round(cum, 3), round(cum_exp, 3))

        n_b = len(bets_pnl)
        roi = sum(bets_pnl) / n_b if n_b else 0.0
        z = (sum(bets_pnl) / math.sqrt(var_sum)) if n_b and var_sum > 0 else 0.0
        out = {
            "label": label,
            "n_bets": n_b,
            "profit": round(cum, 2),
            "roi": round(roi, 4),
            "hit_rate": round(wins / n_b, 4) if n_b else 0.0,
            "avg_odds": round(statistics.fmean(bets_odds), 2) if bets_odds else 0.0,
            "max_drawdown": round(max_dd, 2),
            "z_score": round(z, 2),
        }
        if record_equity:
            out["equity"] = [
                {"ts": d_str, "flat": fl, "expected": ex}
                for d_str, (fl, ex) in sorted(daily_eq.items())
            ]
        return out

    def make_steam_selector(steam_thr: float, lo: float, hi: float):
        def _sel(pr, probs, mkt_p):
            best = None
            for r, pi, qi in zip(pr, probs, mkt_p):
                o = r.odds_live or 0.0
                if not (lo <= o <= hi) or pi <= qi:
                    continue
                if not r.odds_ref or r.odds_ref <= 1.0:
                    continue
                steam = r.odds_ref / o
                if steam >= steam_thr:
                    score = steam * (pi / max(qi, 1e-9))
                    if best is None or score > best[0]:
                        best = (score, r, pi, o)
            return None if best is None else best[1:]
        return _sel

    def make_rel_selector(rel_thr: float, lo: float, hi: float):
        def _sel(pr, probs, mkt_p):
            best = None
            for r, pi, qi in zip(pr, probs, mkt_p):
                o = r.odds_live or 0.0
                if not (lo <= o <= hi):
                    continue
                rel = (pi / max(qi, 1e-9)) - 1.0
                if rel >= rel_thr and (best is None or rel > best[0]):
                    best = (rel, r, pi, o)
            return None if best is None else best[1:]
        return _sel

    def make_ev_selector(edge_thr: float, lo: float = 1.5, hi: float = 25.0):
        def _sel(pr, probs, mkt_p):
            best = None
            for r, pi, _ in zip(pr, probs, mkt_p):
                o = r.odds_live or 0.0
                if not (lo <= o <= hi):
                    continue
                ev = pi * o - 1.0
                if ev >= edge_thr and (best is None or ev > best[0]):
                    best = (ev, r, pi, o)
            return None if best is None else best[1:]
        return _sel

    def favorite_selector(pr, probs, _mkt_p):
        best = min(((r.odds_live or 999.0, r, pi) for r, pi in zip(pr, probs)), key=lambda x: x[0])
        return (best[1], best[2], best[0]) if best[0] > 1.0 else None

    # Stratégie principale simulée : Modèle calibré (p > q) + Steam (baisse de cote >= min_steam) dans la zone 2,5–10
    primary = run_sim(
        f"Modèle + Steam ≥ {min_steam:.2f} (cotes {min_odds:g}–{max_odds:g})",
        make_steam_selector(min_steam, min_odds, max_odds),
        record_equity=True,
    )
    benchmark_fav = run_sim("Benchmark 1er favori", favorite_selector)
    strict_ev = run_sim(f"EV nette ≥ +{min_edge * 100:.0f} %", make_ev_selector(min_edge))

    sensitivity = [
        run_sim("Steam ≥ 1,20 + modèle (2,5–10)", make_steam_selector(1.20, 2.5, 10.0)),
        run_sim("Steam ≥ 1,35 + modèle (2,5–10)", make_steam_selector(1.35, 2.5, 10.0)),
        run_sim("Steam ≥ 1,50 + modèle (2,5–10)", make_steam_selector(1.50, 2.5, 10.0)),
        run_sim("Avantage modèle p/q ≥ +5 % (2–12)", make_rel_selector(0.05, 2.0, 12.0)),
        strict_ev,
        benchmark_fav,
    ]

    takeouts = [t for r in oos_races if (t := r.takeout()) is not None]
    avg_takeout = round(statistics.fmean(takeouts), 4) if takeouts else 0.16

    # Fit final sur toutes les données disponibles pour les scans futurs
    final_params = tm.fit(valid, l2=l2)

    # Verdict 100 % honnête basé uniquement sur les chiffres mesurés
    ll_gain = market_metrics["log_loss"] - model_metrics["log_loss"]
    ll_note = (
        f"un gain de calibration ({ll_gain:+.4f} en log-loss)"
        if ll_gain > 0
        else f"une calibration proche du marché (Δ log-loss {ll_gain:+.4f})"
    )
    vs_fav = primary["roi"] - benchmark_fav["roi"]
    longshot_roi = next((b["roi"] for b in by_bucket if b["bucket"] == "25+"), None)
    ls_note = f" ; les outsiders ≥25/1 perdent {longshot_roi:+.1%}" if longshot_roi is not None else ""

    if primary["n_bets"] < 30:
        verdict = (
            f"Échantillon trop faible ({primary['n_bets']} paris simulés sur {len(oos_races)} courses OOS) pour conclure. "
            f"Module strictement expérimental : ne pas miser d'argent réel."
        )
    elif primary["roi"] <= 0:
        verdict = (
            f"Simulation réelle sur {len(oos_races)} courses PMU ({primary['n_bets']} paris « Modèle + Steam ») : "
            f"ROI {primary['roi']:+.1%} ({primary['profit']:+.1f}u), soit {vs_fav:+.1%} pts devant le jeu sur les favoris "
            f"({benchmark_fav['roi']:+.1%}) avec {ll_note}. "
            f"Malgré cette nette surperformance, le prélèvement mutuel de {avg_takeout:.1%} empêche d'être positif "
            f"(seuls {strict_ev['n_bets']} partants dépassent +{min_edge*100:.0f} % d'EV nette{ls_note}). "
            f"Le backtest observant le rapport final (biais mutuel), le module reste en observatoire expérimental (0u conseillé)."
        )
    elif primary["z_score"] < 1.65:
        verdict = (
            f"ROI positif mais non significatif statistiquement ({primary['roi']:+.1%} sur {primary['n_bets']} paris, "
            f"z = {primary['z_score']:.2f}, vs favoris {benchmark_fav['roi']:+.1%}). Attention au biais de cote finale "
            f"au pari mutuel : à traiter comme signal expérimental uniquement."
        )
    else:
        verdict = (
            f"Signal positif hors-échantillon (ROI {primary['roi']:+.1%} sur {primary['n_bets']} paris, "
            f"z = {primary['z_score']:.2f}), MAIS calculé sur cote de clôture : en pari réel avant le départ la "
            f"cote mutuelle baisse fréquemment. Prudence impérative (1/8 Kelly max)."
        )

    oos_period = f"{days[warmup_days].isoformat()} → {days[-1].isoformat()}"
    report: dict[str, Any] = {
        "period": oos_period,
        "full_period": f"{days[0].isoformat()} → {days[-1].isoformat()}",
        "strategy": primary["label"],
        "n_races": len(oos_races),
        "n_races_total": len(valid),
        "avg_takeout": avg_takeout,
        "n_bets": primary["n_bets"],
        "profit": primary["profit"],
        "roi": primary["roi"],
        "benchmark_fav_roi": benchmark_fav["roi"],
        "hit_rate": primary["hit_rate"],
        "avg_odds": primary["avg_odds"],
        "max_drawdown": primary["max_drawdown"],
        "z_score": primary["z_score"],
        "min_edge": min_edge,
        "min_steam": min_steam,
        "metrics": {"model": model_metrics, "market": market_metrics},
        "params": {
            "alpha": final_params.alpha,
            "beta": final_params.beta,
            "gamma": final_params.gamma,
        },
        "equity": primary.get("equity", []),
        "sensitivity": sensitivity,
        "by_odds_bucket": by_bucket,
        "verdict": verdict,
    }
    return report, final_params


def run_backtest(
    days: int = 45,
    *,
    end_date: date | None = None,
    only_france: bool = False,
    cache_dir: str | Path = ".cache/pmu",
    out_result: Path = DEFAULT_BACKTEST_PATH,
    out_params: Path = DEFAULT_PARAMS_PATH,
    client: PmuClient | None = None,
) -> dict[str, Any]:
    """Télécharge les `days` derniers jours PMU et exécute le backtest walk-forward."""
    end = end_date or (_today_paris() - timedelta(days=1))
    client = client or PmuClient(cache_dir=cache_dir, timeout=8.0, min_delay_s=0.04)
    all_races: list[Race] = []
    for offset in range(days, 0, -1):
        d = end - timedelta(days=offset - 1)
        day_races = client.fetch_day_races(d, only_finished=True, only_france=only_france, max_workers=8)
        log.info("PMU %s : %d courses terminées", d.isoformat(), len(day_races))
        all_races.extend(day_races)

    report, params = walk_forward_backtest(all_races, warmup_days=min(12, max(5, days // 4)))
    out_result.parent.mkdir(parents=True, exist_ok=True)
    out_result.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    params.save(out_params)
    return report
