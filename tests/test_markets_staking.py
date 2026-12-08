"""Tests des marchés (groupement de lignes, libellés FR) et de la gestion de mises (Kelly)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from valuebet import markets as mk
from valuebet import staking as st
from valuebet.models import BookMarket, Event, Outcome


def _ev() -> Event:
    return Event("e1", "soccer_france_ligue_one", "Ligue 1", datetime(2026, 12, 10, 20, 0, tzinfo=timezone.utc),
                 "PSG", "Lyon")


def test_spreads_line_key_aligns_opposite_signs() -> None:
    ev = _ev()
    bm = BookMarket("spreads", [Outcome("PSG", 1.95, -1.5), Outcome("Lyon", 1.90, +1.5)])
    lines = mk.group_lines(bm, ev)
    assert list(lines.keys()) == ["-1.5"]
    assert set(lines["-1.5"].keys()) == {"PSG", "Lyon"}


def test_totals_multiple_lines_and_duplicate_best_price() -> None:
    ev = _ev()
    bm = BookMarket(
        "totals",
        [
            Outcome("Over", 1.85, 2.5),
            Outcome("Over", 1.92, 2.5),  # doublon : on garde la meilleure cote
            Outcome("Under", 1.95, 2.5),
            Outcome("Over", 2.90, 3.5),
            Outcome("Under", 1.40, 3.5),
            Outcome("Over", 1.0, 1.5),  # cote <= 1 ignorée
        ],
    )
    lines = mk.group_lines(bm, ev)
    assert set(lines) == {"2.5", "3.5"}
    assert lines["2.5"]["Over"].price == 1.92


def test_french_labels() -> None:
    ev = _ev()
    assert mk.sport_group("soccer_france_ligue_one") == "Football"
    assert mk.sport_group("rugbyunion_top14") == "Rugby"
    assert mk.market_label("h2h", None, 3) == "1N2"
    assert mk.market_label("h2h", None, 2) == "Vainqueur"
    assert mk.market_label("totals", 2.5, 2) == "Plus/Moins 2,5"
    assert mk.selection_label("h2h", "Draw", None, ev) == "Match nul"
    assert mk.selection_label("h2h", "PSG", None, ev) == "PSG gagne"
    assert mk.selection_label("totals", "Over", 2.5, ev) == "Plus de 2,5"
    assert mk.selection_label("totals", "Under", 2.5, ev) == "Moins de 2,5"
    assert mk.selection_label("spreads", "PSG", -1.5, ev) == "PSG (-1,5)"
    assert mk.selection_label("spreads", "Lyon", 1.5, ev) == "Lyon (+1,5)"


def test_kelly_math_and_clamping() -> None:
    # p=0.55, o=2.0 -> f* = (1.10 - 1) / 1 = 0.10
    assert st.kelly_full(0.55, 2.0) == pytest.approx(0.10)
    # EV négative -> 0
    assert st.kelly_full(0.45, 2.0) == 0.0
    assert st.kelly_full(0.5, 1.0) == 0.0
    assert st.kelly_full(1.0, 2.0) == 0.0

    # 1/4 Kelly plafonné à 2 %
    assert st.kelly_stake_fraction(0.55, 2.0, 0.25, 0.02) == pytest.approx(0.02)
    assert st.kelly_stake_fraction(0.52, 2.0, 0.25, 0.02) == pytest.approx(0.01)

    frac, amt = st.stake(0.52, 2.0, bankroll=1000.0, fraction=0.25, cap=0.02, step=0.5, minimum=1.0)
    assert frac == pytest.approx(0.01)
    assert amt == 10.0

    # En dessous du minimum -> 0
    _, tiny = st.stake(0.501, 2.0, bankroll=100.0, fraction=0.25, cap=0.02, step=0.5, minimum=1.0)
    assert tiny == 0.0
