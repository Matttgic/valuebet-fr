"""Backtest walk-forward chronologique sur données réelles PMU (Simple Gagnant).

Règles strictes d'intégrité scientifique :
  * Aucune fuite de données : les prédictions du jour d utilisent UNIQUEMENT un modèle calibré sur
    les journées strictement antérieures (< d).
  * Évaluation par tranche de cote pour mesurer empiriquement le biais favori-outsider du PMU.
  * Prise en compte honnête du biais d'exécution : en backtest on utilise la cote de clôture
    (dernierRapportDirect), alors qu'en réel le parieur mise avant le départ et subit un risque de
    baisse de cote au mutuel.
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
    min_odds: float = 1.5,
    max_odds: float = 25.0,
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
                # En dead heat le rapport est divisé par le nombre d'ex-aequo (approximation standard)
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

    # Simulation de la stratégie de pari (1u par sélection dépassant min_edge)
    def simulate(edge_threshold: float) -> dict[str, Any]:
        bets_pnl: list[float] = []
        bets_odds: list[float] = []
        wins = 0.0
        var_sum = 0.0
        cum = 0.0
        peak = 0.0
        max_dd = 0.0
        for race, probs in zip(oos_races, oos_model_probs):
            pr = race.priced_runners
            win_nums = set(race.winners) or {r.num for r in pr if r.finish == 1}
            n_winners = max(1, sum(1 for r in pr if r.num in win_nums))
            # Au plus 1 pari par course : meilleure EV si > seuil
            best_cand = None
            for r, pi in zip(pr, probs):
                o = r.odds_live or 0.0
                if not min_odds <= o <= max_odds:
                    continue
                ev = pi * o - 1.0
                if ev >= edge_threshold and (best_cand is None or ev > best_cand[0]):
                    best_cand = (ev, r, pi, o)
            if best_cand is None:
                continue
            _, r, pi, o = best_cand
            if r.num in win_nums:
                pnl = (o / n_winners) - 1.0
                wins += 1.0 / n_winners
            else:
                pnl = -1.0
            bets_pnl.append(pnl)
            bets_odds.append(o)
            var_sum += pi * (1.0 - pi) * (o ** 2)
            cum += pnl
            peak = max(peak, cum)
            max_dd = max(max_dd, peak - cum)

        n_b = len(bets_pnl)
        roi = sum(bets_pnl) / n_b if n_b else 0.0
        z = (sum(bets_pnl) / math.sqrt(var_sum)) if n_b and var_sum > 0 else 0.0
        return {
            "min_edge": edge_threshold,
            "n_bets": n_b,
            "profit": round(cum, 2),
            "roi": round(roi, 4),
            "hit_rate": round(wins / n_b, 4) if n_b else 0.0,
            "avg_odds": round(statistics.fmean(bets_odds), 2) if bets_odds else 0.0,
            "max_drawdown": round(max_dd, 2),
            "z_score": round(z, 2),
        }

    primary = simulate(min_edge)
    sensitivity = [simulate(e) for e in (0.03, 0.05, 0.08, 0.12, 0.18)]
    takeouts = [t for r in oos_races if (t := r.takeout()) is not None]
    avg_takeout = round(statistics.fmean(takeouts), 4) if takeouts else 0.16

    # Fit final sur toutes les données disponibles pour les scans futurs
    final_params = tm.fit(valid, l2=l2)

    # Verdict 100 % honnête basé uniquement sur les chiffres mesurés
    ll_gain = market_metrics["log_loss"] - model_metrics["log_loss"]
    longshot_roi = next((b["roi"] for b in by_bucket if b["bucket"] == "25+"), None)
    ls_note = f" (les gros outsiders ≥25/1 affichent {longshot_roi:+.1%} de ROI)" if longshot_roi is not None else ""
    if len(oos_races) >= 200 and primary["n_bets"] < 10:
        verdict = (
            f"Constat sans appel sur {len(oos_races)} courses PMU réelles : seulement {primary['n_bets']} partant(s) "
            f"dépassent +{min_edge*100:.0f} % d'EV face au prélèvement mutuel de {avg_takeout:.1%} "
            f"(log-loss modèle {model_metrics['log_loss']:.4f} vs marché {market_metrics['log_loss']:.4f}). "
            f"Les cotes PMU reflètent déjà l'essentiel de l'information publique : aucune tranche de cote n'est "
            f"rentable mécaniquement{ls_note}. "
            f"Module maintenu à titre d'observatoire : concentrez votre bankroll sur les paris sportifs à cote fixe."
        )
    elif primary["n_bets"] < 30:
        verdict = (
            f"Échantillon trop faible ({primary['n_bets']} paris sur {len(oos_races)} courses OOS) pour conclure. "
            f"Module strictement expérimental : ne pas miser d'argent réel."
        )
    elif primary["roi"] <= 0:
        verdict = (
            f"Résultat négatif hors-échantillon : ROI {primary['roi']:+.1%} sur {primary['n_bets']} paris "
            f"(prélèvement moyen PMU mesuré : {avg_takeout:.1%}). Le modèle améliore légèrement la calibration "
            f"({ll_gain:+.4f} en log-loss) mais ne suffit pas à surmonter les ~{avg_takeout*100:.0f} % de prélèvement "
            f"mutuel. Module expérimental : ne pas suivre aveuglément en argent réel."
        )
    elif primary["z_score"] < 1.65:
        verdict = (
            f"ROI positif mais non significatif statistiquement ({primary['roi']:+.1%} sur {primary['n_bets']} paris, "
            f"z = {primary['z_score']:.2f}). Attention au biais de cote finale (au mutuel, la cote baisse souvent avant "
            f"le départ). À traiter comme signal expérimental uniquement."
        )
    else:
        verdict = (
            f"Signal prometteur hors-échantillon (ROI {primary['roi']:+.1%} sur {primary['n_bets']} paris, "
            f"z = {primary['z_score']:.2f}), MAIS calculé sur cote de clôture : en pari réel avant le départ la "
            f"cote mutuelle reste incertaine. Prudence impérative (1/8 Kelly max)."
        )

    oos_period = f"{days[warmup_days].isoformat()} → {days[-1].isoformat()}"
    report: dict[str, Any] = {
        "period": oos_period,
        "full_period": f"{days[0].isoformat()} → {days[-1].isoformat()}",
        "n_races": len(oos_races),
        "n_races_total": len(valid),
        "avg_takeout": avg_takeout,
        "n_bets": primary["n_bets"],
        "roi": primary["roi"],
        "hit_rate": primary["hit_rate"],
        "avg_odds": primary["avg_odds"],
        "max_drawdown": primary["max_drawdown"],
        "z_score": primary["z_score"],
        "min_edge": min_edge,
        "metrics": {"model": model_metrics, "market": market_metrics},
        "params": {
            "alpha": final_params.alpha,
            "beta": final_params.beta,
            "gamma": final_params.gamma,
        },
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
