"""Modèle probabiliste de victoire hippique (logit conditionnel / McFadden).

Pour une course avec partants i = 1..K et cotes Simple Gagnant o_i > 1 :
  1. Probabilités implicites normalisées : q_i = (1 / o_i) / Σ_j (1 / o_j).
  2. Variables explicatives par partant :
       x1_i = log(q_i)                                  (force marché + biais favori/outsider)
       x2_i = clip(log(o_ref_i / o_live_i), -1.5, 1.5)  (argent tardif / baisse de cote)
       x3_i = (wins_i + 0.5) / (starts_i + 5) - moy     (taux de victoire lissé centré)
  3. Probabilité modèle : p_i = softmax(α·x1_i + β·x2_i + γ·x3_i).

Estimation de (α, β, γ) par maximum de vraisemblance pénalisé (L2 autour de α=1, β=0, γ=0)
via Newton-Raphson avec hessienne exacte 3×3 en pur Python (zéro dépendance).
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from .pmu_client import Race, Runner

EPS = 1e-12


@dataclass
class TurfModelParams:
    alpha: float = 1.0  # > 1 : favoris sous-estimés / outsiders surestimés (biais favori-outsider)
    beta: float = 0.0  # > 0 : baisse de cote tardive (« argent informé ») prédictive
    gamma: float = 0.0  # > 0 : forme historique ajoute de l'information au-delà du marché
    l2: float = 1.0
    version: int = 1
    n_races: int = 0
    trained_period: str = ""

    def save(self, path: str | Path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> TurfModelParams:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})


def normalized_implied(runners: Sequence[Runner]) -> list[float]:
    """q_i = (1/o_i) / Σ(1/o_j) sur les partants disposant d'une cote valide."""
    inv = [1.0 / r.odds_live for r in runners if r.odds_live and r.odds_live > 1.0]
    if len(inv) != len(runners) or not inv:
        raise ValueError("tous les partants doivent avoir une cote > 1")
    s = sum(inv)
    return [x / s for x in inv]


def race_features(runners: Sequence[Runner]) -> list[tuple[float, float, float]]:
    """Construit la matrice de features (x1, x2, x3) pour les partants d'une course."""
    q = normalized_implied(runners)
    raw_wr = [(r.wins + 0.5) / (r.starts + 5.0) for r in runners]
    mean_wr = sum(raw_wr) / len(raw_wr)
    feats: list[tuple[float, float, float]] = []
    for r, qi, wr in zip(runners, q, raw_wr):
        x1 = math.log(max(qi, EPS))
        if r.odds_ref and r.odds_ref > 1.0 and r.odds_live and r.odds_live > 1.0:
            x2 = max(-1.5, min(1.5, math.log(r.odds_ref / r.odds_live)))
        else:
            x2 = 0.0
        x3 = wr - mean_wr
        feats.append((x1, x2, x3))
    return feats


def _softmax(scores: Sequence[float]) -> list[float]:
    m = max(scores)
    exps = [math.exp(s - m) for s in scores]
    t = sum(exps)
    return [e / t for e in exps]


def predict_probs(runners: Sequence[Runner], params: TurfModelParams) -> list[float]:
    """Probabilités de victoire prédites par le modèle (somment à 1)."""
    if len(runners) < 2:
        return [1.0] * len(runners)
    feats = race_features(runners)
    scores = [params.alpha * x1 + params.beta * x2 + params.gamma * x3 for x1, x2, x3 in feats]
    return _softmax(scores)


def _solve_3x3(A: list[list[float]], b: list[float]) -> list[float] | None:
    """Résout A·x = b (3×3) par élimination de Gauss avec pivotage partiel."""
    M = [row[:] + [bi] for row, bi in zip(A, b)]
    for col in range(3):
        piv = max(range(col, 3), key=lambda r: abs(M[r][col]))
        if abs(M[piv][col]) < 1e-12:
            return None
        M[col], M[piv] = M[piv], M[col]
        div = M[col][col]
        for j in range(col, 4):
            M[col][j] /= div
        for r in range(3):
            if r != col:
                f = M[r][col]
                for j in range(col, 4):
                    M[r][j] -= f * M[col][j]
    return [M[0][3], M[1][3], M[2][3]]


def _extract_training_races(races: Sequence[Race]) -> list[tuple[list[tuple[float, float, float]], list[float]]]:
    """Convertit les courses terminées valides en couples (features, poids_gagnants)."""
    dataset = []
    for race in races:
        pr = race.priced_runners
        if len(pr) < 4:
            continue
        win_nums = set(race.winners) or {r.num for r in pr if r.finish == 1}
        win_idx = [i for i, r in enumerate(pr) if r.num in win_nums]
        if not win_idx:
            continue
        # Gère les ex-aequo (dead heat) par poids égal 1/len(win_idx)
        y = [0.0] * len(pr)
        w = 1.0 / len(win_idx)
        for i in win_idx:
            y[i] = w
        dataset.append((race_features(pr), y))
    return dataset


def fit(races: Sequence[Race], l2: float = 1.0, max_iter: int = 30) -> TurfModelParams:
    """Estime (α, β, γ) par maximum de vraisemblance pénalisé (Newton-Raphson)."""
    data = _extract_training_races(races)
    if len(data) < 20:
        return TurfModelParams(alpha=1.0, beta=0.0, gamma=0.0, l2=l2, n_races=len(data))

    # Prior : α0=1 (marché neutre), β0=0, γ0=0
    prior = (1.0, 0.0, 0.0)
    theta = [1.0, 0.0, 0.0]

    def loss_grad_hess(th: list[float]) -> tuple[float, list[float], list[list[float]]]:
        nll = 0.0
        g = [0.0, 0.0, 0.0]
        H = [[0.0, 0.0, 0.0] for _ in range(3)]
        a, b, c = th
        for feats, y in data:
            scores = [a * x1 + b * x2 + c * x3 for x1, x2, x3 in feats]
            p = _softmax(scores)
            # NLL
            for pi, yi in zip(p, y):
                if yi > 0:
                    nll -= yi * math.log(max(pi, EPS))
            # Espérance des features sous p : E[x]
            ex = [0.0, 0.0, 0.0]
            for pi, x in zip(p, feats):
                ex[0] += pi * x[0]
                ex[1] += pi * x[1]
                ex[2] += pi * x[2]
            # Gradient : Σ (p_i - y_i) x_i
            for pi, yi, x in zip(p, y, feats):
                d = pi - yi
                g[0] += d * x[0]
                g[1] += d * x[1]
                g[2] += d * x[2]
            # Hessienne : Cov_p(x) = Σ p_i (x_i - E[x])(x_i - E[x])^T (toujours SDP !)
            for pi, x in zip(p, feats):
                dx = (x[0] - ex[0], x[1] - ex[1], x[2] - ex[2])
                for r in range(3):
                    for col in range(3):
                        H[r][col] += pi * dx[r] * dx[col]
        # Régularisation L2 autour du prior (1, 0, 0)
        for j in range(3):
            diff = th[j] - prior[j]
            nll += 0.5 * l2 * diff * diff
            g[j] += l2 * diff
            H[j][j] += l2 + 1e-6
        return nll, g, H

    for _ in range(max_iter):
        cur_loss, g, H = loss_grad_hess(theta)
        step = _solve_3x3(H, [-g[0], -g[1], -g[2]])
        if step is None:
            break
        # Recherche linéaire (Armijo) pour garantir la décroissance
        scale = 1.0
        improved = False
        while scale >= 1e-4:
            cand = [theta[j] + scale * step[j] for j in range(3)]
            cand_loss, _, _ = loss_grad_hess(cand)
            if cand_loss <= cur_loss:
                theta = cand
                improved = True
                break
            scale *= 0.5
        if not improved or max(abs(scale * s) for s in step) < 1e-7:
            break

    days = sorted({r.day for r in races})
    period = f"{days[0].isoformat()} → {days[-1].isoformat()}" if days else ""
    return TurfModelParams(
        alpha=round(theta[0], 5),
        beta=round(theta[1], 5),
        gamma=round(theta[2], 5),
        l2=l2,
        n_races=len(data),
        trained_period=period,
    )


def evaluate_predictions(races: Sequence[Race], probs_by_race: Sequence[list[float]]) -> dict[str, float]:
    """Log-loss et Brier score moyens par course (plus bas = mieux calibré)."""
    ll = 0.0
    brier = 0.0
    n = 0
    for race, probs in zip(races, probs_by_race):
        pr = race.priced_runners
        win_nums = set(race.winners) or {r.num for r in pr if r.finish == 1}
        win_idx = [i for i, r in enumerate(pr) if r.num in win_nums]
        if not win_idx or len(probs) != len(pr):
            continue
        w = 1.0 / len(win_idx)
        for i in win_idx:
            ll -= w * math.log(max(probs[i], EPS))
        for i, pi in enumerate(probs):
            yi = w if i in win_idx else 0.0
            brier += (pi - yi) ** 2
        n += 1
    return {
        "n_races": n,
        "log_loss": round(ll / n, 5) if n else 0.0,
        "brier": round(brier / n, 5) if n else 0.0,
    }
