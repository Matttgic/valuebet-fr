"""Gestion des mises : critère de Kelly fractionné, plafonné et arrondi."""

from __future__ import annotations

import math


def kelly_full(prob: float, odds: float) -> float:
    """Fraction de Kelly pleine f* = (p·o − 1) / (o − 1). Négative ⇒ ne pas parier (renvoie 0)."""
    if odds <= 1.0 or not 0.0 < prob < 1.0:
        return 0.0
    f = (prob * odds - 1.0) / (odds - 1.0)
    return max(0.0, f)


def kelly_stake_fraction(prob: float, odds: float, fraction: float, cap: float) -> float:
    """Kelly fractionné (ex. 1/4) plafonné à `cap` de la bankroll.

    Pourquoi fractionné : la probabilité « juste » est une estimation bruitée ; Kelly plein sur une
    probabilité surestimée ruine la bankroll. 1/4 Kelly garde ~75 % de la croissance avec bien
    moins de variance.
    """
    return min(kelly_full(prob, odds) * fraction, cap)


def round_stake(amount: float, step: float, minimum: float) -> float:
    if amount <= 0:
        return 0.0
    if step > 0:
        amount = math.floor(amount / step + 1e-9) * step
    if amount < minimum:
        return 0.0
    return round(amount, 2)


def stake(prob: float, odds: float, bankroll: float, fraction: float, cap: float, step: float = 0.5,
          minimum: float = 1.0) -> tuple[float, float]:
    """Renvoie (fraction de bankroll, mise en euros arrondie)."""
    f = kelly_stake_fraction(prob, odds, fraction, cap)
    return f, round_stake(f * bankroll, step, minimum)
