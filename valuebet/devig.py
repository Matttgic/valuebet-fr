"""Mathématiques de suppression de la marge (« dévig »).

Un bookmaker affiche des cotes dont les probabilités implicites (1/cote) somment à plus de 1 :
l'excédent est sa marge (overround). Pour obtenir la probabilité « juste » d'une issue, on retire
cette marge. Plusieurs modèles existent car la marge n'est pas répartie uniformément (biais
favori/outsider). On les implémente tous et le moteur peut exiger qu'une value soit positive
sous chacun d'eux (« robust »).

Toutes les fonctions prennent une liste de cotes décimales (> 1) d'un marché complet et mutuellement
exclusif (1N2, vainqueur, plus/moins…) et renvoient une liste de probabilités qui somme à 1.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence

METHODS: tuple[str, ...] = ("multiplicative", "additive", "power", "shin")

_EPS = 1e-12


class DevigError(ValueError):
    """Marché invalide pour le dévig (cotes manquantes, ≤ 1, une seule issue…)."""


def implied(odds: Sequence[float]) -> list[float]:
    """Probabilités implicites brutes 1/cote, avec validation."""
    if len(odds) < 2:
        raise DevigError("un marché doit avoir au moins 2 issues")
    out: list[float] = []
    for o in odds:
        if o is None or not isinstance(o, (int, float)) or math.isnan(o) or o <= 1.0:
            raise DevigError(f"cote invalide: {o!r}")
        out.append(1.0 / o)
    return out


def overround(odds: Sequence[float]) -> float:
    """Marge du marché : somme des probabilités implicites - 1 (0.05 = 5 %)."""
    return sum(implied(odds)) - 1.0


def multiplicative(odds: Sequence[float]) -> list[float]:
    """Normalisation proportionnelle (méthode « basique »)."""
    q = implied(odds)
    s = sum(q)
    return [x / s for x in q]


def additive(odds: Sequence[float]) -> list[float]:
    """Retire la même quantité de marge à chaque issue.

    Peut produire des probabilités négatives sur les gros outsiders : dans ce cas on retombe sur la
    méthode multiplicative (comportement documenté et testé).
    """
    q = implied(odds)
    n = len(q)
    m = (sum(q) - 1.0) / n
    p = [x - m for x in q]
    if min(p) <= 0:
        return multiplicative(odds)
    return p


def power(odds: Sequence[float]) -> list[float]:
    """Méthode puissance : p_i = q_i^k avec k tel que Σ p_i = 1 (résolu par bissection)."""
    q = implied(odds)
    s = sum(q)
    if abs(s - 1.0) < 1e-12:
        return list(q)

    def total(k: float) -> float:
        return sum(x**k for x in q)

    # Σ q^k est décroissante en k (q < 1). Si s > 1 il faut k > 1, sinon k < 1.
    lo, hi = (1.0, 2.0) if s > 1 else (0.05, 1.0)
    if s > 1:
        while total(hi) > 1.0:
            hi *= 2.0
            if hi > 1e4:
                return multiplicative(odds)
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if total(mid) > 1.0:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-14:
            break
    k = (lo + hi) / 2.0
    p = [x**k for x in q]
    t = sum(p)
    return [x / t for x in p]


def shin(odds: Sequence[float]) -> list[float]:
    """Modèle de Shin (1993) : suppose une proportion z de parieurs initiés.

    p_i = (sqrt(z² + 4(1-z) q_i² / S) - z) / (2(1-z)), avec z tel que Σ p_i = 1.
    Corrige le biais favori/outsider ; recommandé pour le football 1N2.
    """
    q = implied(odds)
    s = sum(q)
    if s <= 1.0 + 1e-12:
        # Pas de marge (ou sous-round) : le modèle n'est pas défini, on normalise.
        return multiplicative(odds)

    def probs(z: float) -> list[float]:
        return [(math.sqrt(z * z + 4.0 * (1.0 - z) * x * x / s) - z) / (2.0 * (1.0 - z)) for x in q]

    lo, hi = 0.0, 0.999
    for _ in range(200):
        mid = (lo + hi) / 2.0
        if sum(probs(mid)) > 1.0:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-14:
            break
    p = probs((lo + hi) / 2.0)
    t = sum(p)
    return [x / t for x in p]


_FUNCS: dict[str, Callable[[Sequence[float]], list[float]]] = {
    "multiplicative": multiplicative,
    "additive": additive,
    "power": power,
    "shin": shin,
}


def devig(odds: Sequence[float], method: str = "power") -> list[float]:
    """Applique la méthode demandée."""
    try:
        fn = _FUNCS[method]
    except KeyError as exc:
        raise DevigError(f"méthode inconnue: {method!r} (attendu: {', '.join(METHODS)})") from exc
    return fn(odds)


def devig_all(odds: Sequence[float]) -> dict[str, list[float]]:
    """Toutes les méthodes d'un coup (pour le contrôle de robustesse)."""
    return {m: _FUNCS[m](odds) for m in METHODS}


def combine(prob_sets: Sequence[Sequence[float]], weights: Sequence[float] | None = None) -> list[float]:
    """Combine plusieurs vecteurs de probabilités (plusieurs références) par moyenne pondérée
    des log-odds, puis renormalise. Plus robuste qu'une moyenne arithmétique pour les extrêmes."""
    if not prob_sets:
        raise DevigError("aucune référence à combiner")
    n = len(prob_sets[0])
    if any(len(p) != n for p in prob_sets):
        raise DevigError("références de tailles différentes")
    w = list(weights) if weights is not None else [1.0] * len(prob_sets)
    tw = sum(w)
    if tw <= 0:
        raise DevigError("poids nuls")
    out = []
    for i in range(n):
        acc = 0.0
        for p, wi in zip(prob_sets, w):
            x = min(max(p[i], _EPS), 1 - _EPS)
            acc += wi * math.log(x / (1 - x))
        lo = acc / tw
        out.append(1.0 / (1.0 + math.exp(-lo)))
    t = sum(out)
    return [x / t for x in out]


def expected_value(prob: float, odds: float) -> float:
    """Espérance de gain par unité misée : p × cote − 1."""
    return prob * odds - 1.0


def fair_odds(prob: float) -> float:
    return 1.0 / prob if prob > 0 else float("inf")
