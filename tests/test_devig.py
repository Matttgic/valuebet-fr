"""Tests exhaustifs des méthodes de dévig (suppression de marge)."""

from __future__ import annotations

import math

import pytest

from valuebet import devig as dv


@pytest.mark.parametrize(
    "odds",
    [
        [1.91, 1.91],
        [1.30, 3.60],
        [1.45, 4.50, 7.20],
        [2.40, 3.25, 3.10],
        [1.12, 8.50, 21.0],
        [3.2, 4.5, 6.0, 9.0, 14.0, 22.0, 35.0],
    ],
)
@pytest.mark.parametrize("method", dv.METHODS)
def test_devig_sums_to_one_and_in_unit_interval(odds: list[float], method: str) -> None:
    probs = dv.devig(odds, method)
    assert len(probs) == len(odds)
    assert math.isclose(sum(probs), 1.0, rel_tol=1e-9, abs_tol=1e-9)
    assert all(0.0 < p < 1.0 for p in probs)
    # L'ordre des probabilités respecte l'ordre inverse des cotes
    for i in range(len(odds) - 1):
        if odds[i] < odds[i + 1]:
            assert probs[i] > probs[i + 1]


def test_fair_zero_margin_market_unchanged() -> None:
    odds = [2.0, 4.0, 4.0]  # 0.5 + 0.25 + 0.25 = 1.0
    assert math.isclose(dv.overround(odds), 0.0, abs_tol=1e-12)
    for method in dv.METHODS:
        probs = dv.devig(odds, method)
        assert probs == pytest.approx([0.5, 0.25, 0.25], abs=1e-9)


def test_underround_market_still_normalizes() -> None:
    odds = [2.2, 2.2]  # somme implicite < 1 (arbitrage)
    for method in dv.METHODS:
        probs = dv.devig(odds, method)
        assert probs == pytest.approx([0.5, 0.5], abs=1e-9)


def test_favorite_longshot_bias_correction() -> None:
    """Power et Shin chargent davantage la marge sur l'outsider que Multiplicative."""
    odds = [1.25, 6.0, 13.0]
    mult = dv.multiplicative(odds)
    pwr = dv.power(odds)
    sh = dv.shin(odds)
    assert pwr[0] > mult[0]
    assert sh[0] > mult[0]
    assert pwr[2] < mult[2]
    assert sh[2] < mult[2]


def test_additive_falls_back_cleanly_on_extreme_longshot() -> None:
    # Marge élevée + gros outsider : x - m serait négatif sans repli
    odds = [1.05, 50.0]
    probs = dv.additive(odds)
    assert all(p > 0 for p in probs)
    assert math.isclose(sum(probs), 1.0, abs_tol=1e-9)


@pytest.mark.parametrize("bad", [[], [2.0], [1.0, 2.0], [-1.5, 2.0], [float("nan"), 2.0], [None, 2.0]])
def test_invalid_odds_raise(bad: list) -> None:
    with pytest.raises(dv.DevigError):
        dv.devig(bad, "power")


def test_unknown_method_raises() -> None:
    with pytest.raises(dv.DevigError):
        dv.devig([1.9, 1.9], "bogus")


def test_combine_log_odds_weights_and_symmetry() -> None:
    p1 = [0.6, 0.4]
    p2 = [0.4, 0.6]
    assert dv.combine([p1, p2], [1.0, 1.0]) == pytest.approx([0.5, 0.5], abs=1e-9)
    weighted = dv.combine([p1, p2], [3.0, 1.0])
    assert weighted[0] > 0.5
    assert math.isclose(sum(weighted), 1.0, abs_tol=1e-9)

    with pytest.raises(dv.DevigError):
        dv.combine([])
    with pytest.raises(dv.DevigError):
        dv.combine([[0.5, 0.5], [0.3, 0.3, 0.4]])
    with pytest.raises(dv.DevigError):
        dv.combine([p1], [0.0])


def test_expected_value_and_fair_odds() -> None:
    assert dv.expected_value(0.5, 2.10) == pytest.approx(0.05)
    assert dv.expected_value(0.5, 1.90) == pytest.approx(-0.05)
    assert dv.fair_odds(0.5) == pytest.approx(2.0)
    assert math.isinf(dv.fair_odds(0.0))
