"""Tests unitaires et d'intégration du module hippique (100 % hors-ligne, zéro réseau)."""

from __future__ import annotations

import copy
import json
import math
import random
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from valuebet.turf import backtest as bt
from valuebet.turf import model as tm
from valuebet.turf import pmu_client as pc
from valuebet.turf import scan as sc

FIXTURE_PROGRAMME = {
    "programme": {
        "reunions": [
            {
                "numOfficiel": 1,
                "hippodrome": {"libelleCourt": "VINCENNES", "libelleLong": "PARIS-VINCENNES"},
                "pays": {"code": "FRA"},
                "courses": [
                    {
                        "numOrdre": 1,
                        "heureDepart": 1796648220000,
                        "libelle": "PRIX DES MATHES",
                        "discipline": "ATTELE",
                        "distance": 2700,
                        "statut": "ARRIVEE_DEFINITIVE_COMPLETE",
                        "arriveeDefinitive": True,
                        "ordreArrivee": [[2], [1], [3]],
                    },
                    {
                        "numOrdre": 2,
                        "heureDepart": 1796650000000,
                        "libelle": "PRIX ANNULE",
                        "discipline": "PLAT",
                        "distance": 1600,
                        "statut": "COURSE_ANNULEE",
                    },
                ],
            }
        ]
    }
}

FIXTURE_PARTICIPANTS = {
    "participants": [
        {
            "numPmu": 1, "nom": "FAVORI DU NORD", "statut": "PARTANT", "ordreArrivee": 2,
            "nombreCourses": 20, "nombreVictoires": 6,
            "dernierRapportDirect": {"rapport": 1.8, "favoris": True, "nombreIndicateurTendance": -0.2},
            "dernierRapportReference": {"rapport": 2.2},
        },
        {
            "numPmu": 2, "nom": "ECLAIR DE FEU", "statut": "PARTANT", "ordreArrivee": 1,
            "nombreCourses": 15, "nombreVictoires": 4,
            "dernierRapportDirect": {"rapport": 3.2, "favoris": False},
            "dernierRapportReference": {"rapport": 4.8},
        },
        {
            "numPmu": 3, "nom": "OUTSIDER VERT", "statut": "PARTANT", "ordreArrivee": 3,
            "nombreCourses": 10, "nombreVictoires": 1,
            "dernierRapportDirect": {"rapport": 5.5},
            "dernierRapportReference": {"rapport": 4.9},
        },
        {
            "numPmu": 4, "nom": "NON PARTANT TEST", "statut": "NON_PARTANT",
            "dernierRapportDirect": {"rapport": 5.0},
        },
        {
            "numPmu": 5, "nom": "CHALLENGE BLEU", "statut": "PARTANT", "ordreArrivee": 4,
            "nombreCourses": 8, "nombreVictoires": 0,
            "dernierRapportDirect": {"rapport": 8.0},
            "dernierRapportReference": {"rapport": 7.2},
        },
    ]
}


def test_parse_programme_and_participants_and_non_partants() -> None:
    races = pc.parse_programme(FIXTURE_PROGRAMME, date(2026, 12, 7))
    assert len(races) == 2
    assert races[0].race_id == "R1C1"
    assert races[0].status == "done"
    assert races[0].winners == [2]
    assert races[1].status == "cancelled"

    runners = pc.parse_participants(FIXTURE_PARTICIPANTS)
    assert len(runners) == 5
    races[0].runners = runners
    assert len(races[0].active_runners) == 4
    assert all(r.num != 4 for r in races[0].active_runners)
    assert len(races[0].priced_runners) == 4

    takeout = races[0].takeout()
    assert takeout is not None and 0.0 < takeout < 0.35

    q = tm.normalized_implied(races[0].priced_runners)
    assert math.isclose(sum(q), 1.0, abs_tol=1e-9)
    assert q[0] > q[1] > q[2] > q[3]


def test_pmu_client_uses_disk_cache_for_past_days(tmp_path: Path) -> None:
    calls = 0

    def fake_transport(url: str, timeout: float):
        nonlocal calls
        calls += 1
        if url.endswith("/participants"):
            return 200, json.dumps(FIXTURE_PARTICIPANTS).encode()
        return 200, json.dumps(FIXTURE_PROGRAMME).encode()

    client = pc.PmuClient(cache_dir=tmp_path / "pmu", min_delay_s=0.0, transport=fake_transport, sleep=lambda _: None)
    r1 = client.fetch_day_races(date(2025, 1, 10), max_workers=1)
    assert len(r1) == 1  # la course annulée est filtrée
    assert calls == 2

    # Deuxième appel : servi depuis le cache disque, zéro appel transport !
    r2 = client.fetch_day_races(date(2025, 1, 10), max_workers=1)
    assert len(r2) == 1
    assert calls == 2


def _synthetic_races(n_days: int, races_per_day: int, true_alpha: float, true_beta: float,
                     true_gamma: float, seed: int = 7) -> list[pc.Race]:
    rng = random.Random(seed)
    races: list[pc.Race] = []
    base = date(2026, 9, 1)
    for d_idx in range(n_days):
        day = date.fromordinal(base.toordinal() + d_idx)
        for c_idx in range(1, races_per_day + 1):
            k = rng.randint(6, 12)
            # Cotes de marché synthétiques (takeout ~16 %)
            raw_w = [rng.expovariate(1.0) + 0.08 for _ in range(k)]
            s = sum(raw_w)
            q = [w / s for w in raw_w]
            odds_live = [round(max(1.15, 1.0 / (qi * 1.19)), 2) for qi in q]
            odds_ref = [round(max(1.15, ol * math.exp(rng.gauss(0.0, 0.25))), 2) for ol in odds_live]
            starts = [rng.randint(3, 30) for _ in range(k)]
            wins = [rng.randint(0, st // 2) for st in starts]
            runners = [
                pc.Runner(
                    num=i + 1, name=f"CHEVAL_{i+1}", status="PARTANT",
                    odds_live=odds_live[i], odds_ref=odds_ref[i], starts=starts[i], wins=wins[i],
                )
                for i in range(k)
            ]
            # Tirage du gagnant selon les vrais paramètres (alpha, beta, gamma)
            true_params = tm.TurfModelParams(alpha=true_alpha, beta=true_beta, gamma=true_gamma)
            probs = tm.predict_probs(runners, true_params)
            u = rng.random()
            acc = 0.0
            win_idx = k - 1
            for i, p in enumerate(probs):
                acc += p
                if u <= acc:
                    win_idx = i
                    break
            runners[win_idx].finish = 1
            races.append(
                pc.Race(
                    day=day, race_id=f"R1C{c_idx}", reunion=1, course=c_idx, hippodrome="VINCENNES",
                    country="FRA", label=f"PRIX {c_idx}",
                    start=datetime(day.year, day.month, day.day, 12 + c_idx % 8, 0, tzinfo=timezone.utc),
                    discipline="ATTELE", distance=2700, status="done", winners=[win_idx + 1], runners=runners,
                )
            )
    return races


def test_mle_recovers_known_synthetic_parameters() -> None:
    """Sur données synthétiques générées avec (α=1.30, β=0.60, γ=2.0), Newton-Raphson retrouve les paramètres."""
    races = _synthetic_races(n_days=25, races_per_day=40, true_alpha=1.30, true_beta=0.60, true_gamma=2.0, seed=99)
    fitted = tm.fit(races, l2=0.1)
    assert abs(fitted.alpha - 1.30) < 0.12
    assert abs(fitted.beta - 0.60) < 0.15
    assert abs(fitted.gamma - 2.0) < 0.80


def test_walk_forward_has_zero_future_leakage() -> None:
    """Modifier radicalement les résultats des 5 derniers jours ne doit JAMAIS changer les prédictions antérieures."""
    races_a = _synthetic_races(n_days=20, races_per_day=10, true_alpha=1.20, true_beta=0.40, true_gamma=0.5, seed=11)
    races_b = copy.deepcopy(races_a)
    # Corrompt les 5 derniers jours dans races_b (force toujours le dernier cheval gagnant)
    cutoff = sorted({r.day for r in races_b})[-5]
    for r in races_b:
        if r.day >= cutoff:
            last = r.runners[-1].num
            r.winners = [last]
            for p in r.runners:
                p.finish = 1 if p.num == last else 2

    # Si on évalue jusqu'à cutoff - 1 jour, les deux jeux doivent donner EXACTEMENT le même backtest
    sub_a = [r for r in races_a if r.day < cutoff]
    sub_b = [r for r in races_b if r.day < cutoff]
    rep_a, _ = bt.walk_forward_backtest(sub_a, warmup_days=8, refit_every_days=2)
    rep_b, _ = bt.walk_forward_backtest(sub_b, warmup_days=8, refit_every_days=2)
    assert rep_a["roi"] == rep_b["roi"]
    assert rep_a["metrics"] == rep_b["metrics"]
    assert rep_a["n_bets"] == rep_b["n_bets"]


def test_scan_payload_matches_data_contract() -> None:
    races = pc.parse_programme(FIXTURE_PROGRAMME, date(2026, 12, 8))
    race = races[0]
    race.status = "open"
    race.runners = pc.parse_participants(FIXTURE_PARTICIPANTS)
    params = tm.TurfModelParams(alpha=1.25, beta=0.35, gamma=0.5, n_races=500)
    bt_data = {
        "period": "2026-10-25 → 2026-12-07", "n_races": 900, "n_bets": 120, "roi": -0.05,
        "hit_rate": 0.14, "avg_odds": 7.2, "max_drawdown": 24.0, "z_score": -0.7,
        "by_odds_bucket": [{"bucket": "1-3", "n": 400, "roi": -0.09, "win_rate": 0.42, "implied": 0.45}],
        "verdict": "Résultat négatif hors-échantillon.",
    }
    payload = sc.build_turf_payload(date(2026, 12, 8), [race], params, bt_data, min_edge=0.05)

    for key in ("schema", "generated_at", "date", "model", "picks", "races", "backtest"):
        assert key in payload
    assert payload["schema"] == 1
    assert len(payload["races"]) == 1
    assert payload["races"][0]["n_runners"] == 4
    # Si ROI négatif, les mises conseillées sont forcées à 0 et reason indique expérimental
    for pick in payload["picks"]:
        assert pick["stake_units"] == 0.0
        assert "Expérimental" in pick["reason"]
