"""Tests du moteur de détection de value bets et de tous ses garde-fous."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from valuebet.config import Config
from valuebet.engine import scan_events
from valuebet.models import BookMarket, BookOdds, Event, Outcome

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


def _book(key: str, title: str, outcomes: list[Outcome], market: str = "h2h", age_min: float = 1.0) -> BookOdds:
    ts = NOW - timedelta(minutes=age_min)
    return BookOdds(key, title, ts, {market: BookMarket(market, outcomes, ts)})


def _match(books: dict[str, BookOdds], hours_ahead: float = 2.0, sport: str = "soccer_france_ligue_one") -> Event:
    return Event("m1", sport, "Ligue 1", NOW + timedelta(hours=hours_ahead), "PSG", "Lyon", books)


def test_detects_clean_grade_a_value_bet() -> None:
    cfg = Config()
    ev = _match({
        "pinnacle": _book("pinnacle", "Pinnacle", [Outcome("PSG", 1.98), Outcome("Draw", 3.60), Outcome("Lyon", 4.10)]),
        "winamax_fr": _book("winamax_fr", "Winamax", [Outcome("PSG", 2.15), Outcome("Draw", 3.30), Outcome("Lyon", 3.40)]),
        "betclic_fr": _book("betclic_fr", "Betclic", [Outcome("PSG", 1.95), Outcome("Draw", 3.40), Outcome("Lyon", 3.60)]),
    })
    res = scan_events([ev], cfg, NOW)
    assert len(res.opportunities) == 1
    opp = res.opportunities[0]
    assert opp.bookmaker == "winamax_fr"
    assert opp.selection == "PSG"
    assert opp.grade == "A"
    assert opp.robust is True
    assert opp.suspect is False
    assert opp.ev > 0.05
    assert opp.stake > 0
    assert "near_kickoff" in opp.flags
    assert "best_price" in opp.flags
    assert opp.other_books == [{"book": "betclic_fr", "title": "Betclic", "odds": 1.95}]


def test_rejects_high_reference_margin() -> None:
    cfg = Config()
    cfg.strategy.max_ref_margin = 0.05
    # Marge Pinnacle artificielle de 12 % -> référence rejetée
    ev = _match({
        "pinnacle": _book("pinnacle", "Pinnacle", [Outcome("PSG", 1.75), Outcome("Draw", 3.20), Outcome("Lyon", 4.20)]),
        "winamax_fr": _book("winamax_fr", "Winamax", [Outcome("PSG", 2.20), Outcome("Draw", 3.20), Outcome("Lyon", 3.50)]),
    })
    res = scan_events([ev], cfg, NOW)
    assert res.opportunities == []
    assert res.rejected.get("ref_margin_too_high", 0) >= 1


def test_rejects_stale_reference_and_flags_stale_target() -> None:
    cfg = Config()
    cfg.strategy.max_ref_age_min = 15
    cfg.strategy.max_target_age_min = 15

    # Référence périmée (40 min) -> rejeté
    ev_stale_ref = _match({
        "pinnacle": _book("pinnacle", "Pinnacle", [Outcome("PSG", 1.95), Outcome("Lyon", 1.95)], age_min=40),
        "winamax_fr": _book("winamax_fr", "Winamax", [Outcome("PSG", 2.20), Outcome("Lyon", 1.75)], age_min=1),
    }, sport="tennis_atp")
    assert scan_events([ev_stale_ref], cfg, NOW).opportunities == []

    # Cible périmée (40 min) -> listée mais flag stale_target et pas grade A
    ev_stale_tgt = _match({
        "pinnacle": _book("pinnacle", "Pinnacle", [Outcome("PSG", 1.95), Outcome("Lyon", 1.95)], age_min=1),
        "winamax_fr": _book("winamax_fr", "Winamax", [Outcome("PSG", 2.20), Outcome("Lyon", 1.75)], age_min=40),
    }, sport="tennis_atp")
    res = scan_events([ev_stale_tgt], cfg, NOW)
    assert len(res.opportunities) == 1
    assert "stale_target" in res.opportunities[0].flags
    assert res.opportunities[0].grade != "A"


def test_secondary_reference_requires_higher_ev() -> None:
    cfg = Config()
    cfg.strategy.min_ev = 0.02
    cfg.strategy.secondary_ref_min_ev = 0.05
    # Seul Betfair présent (EV ~ +3 %) -> rejeté car < secondary_ref_min_ev
    ev = _match({
        "betfair_ex_eu": _book("betfair_ex_eu", "Betfair", [Outcome("PSG", 2.00), Outcome("Lyon", 2.00)]),
        "winamax_fr": _book("winamax_fr", "Winamax", [Outcome("PSG", 2.06), Outcome("Lyon", 1.80)]),
    }, sport="tennis_atp")
    assert scan_events([ev], cfg, NOW).opportunities == []

    # Avec EV +8 % -> accepté mais flag thin_reference
    ev.books["winamax_fr"] = _book("winamax_fr", "Winamax", [Outcome("PSG", 2.16), Outcome("Lyon", 1.72)])
    res = scan_events([ev], cfg, NOW)
    assert len(res.opportunities) == 1
    assert "thin_reference" in res.opportunities[0].flags


def test_marks_suspect_on_extreme_ev_and_outlier() -> None:
    cfg = Config()
    # EV > 25 % -> suspect, stake = 0, score = 0
    ev = _match({
        "pinnacle": _book("pinnacle", "Pinnacle", [Outcome("PSG", 1.95), Outcome("Lyon", 1.95)]),
        "winamax_fr": _book("winamax_fr", "Winamax", [Outcome("PSG", 2.70), Outcome("Lyon", 1.50)]),
    }, sport="tennis_atp")
    res = scan_events([ev], cfg, NOW)
    assert len(res.opportunities) == 1
    assert res.opportunities[0].suspect is True
    assert res.opportunities[0].stake == 0.0
    assert res.opportunities[0].score == 0
    assert res.suspects == 1

    # Outlier (> 1.3x médiane des autres FR et EV > 10 %) même si EV < 25 %
    ev2 = _match({
        "pinnacle": _book("pinnacle", "Pinnacle", [Outcome("PSG", 2.00), Outcome("Lyon", 2.00)]),
        "winamax_fr": _book("winamax_fr", "Winamax", [Outcome("PSG", 2.40), Outcome("Lyon", 1.65)]),
        "betclic_fr": _book("betclic_fr", "Betclic", [Outcome("PSG", 1.80), Outcome("Lyon", 2.00)]),
        "unibet_fr": _book("unibet_fr", "Unibet", [Outcome("PSG", 1.82), Outcome("Lyon", 1.98)]),
    }, sport="tennis_atp")
    res2 = scan_events([ev2], cfg, NOW)
    assert res2.opportunities[0].suspect is True
    assert "outlier" in res2.opportunities[0].flags


def test_rejects_missing_draw_in_reference_for_3way_match() -> None:
    """Critique : ne jamais comparer un 1N2 français contre une référence 2 issues (DNB)."""
    cfg = Config()
    ev = _match({
        "pinnacle": _book("pinnacle", "Pinnacle", [Outcome("PSG", 1.60), Outcome("Lyon", 2.40)]),
        "winamax_fr": _book("winamax_fr", "Winamax", [Outcome("PSG", 2.10), Outcome("Draw", 3.30), Outcome("Lyon", 3.50)]),
    })
    res = scan_events([ev], cfg, NOW)
    assert res.opportunities == []
    assert res.rejected.get("ref_missing_draw", 0) >= 1


def test_time_window_and_odds_bounds() -> None:
    cfg = Config()
    # Match déjà commencé -> ignoré mais fair_line quand même enregistrée
    ev_past = _match({
        "pinnacle": _book("pinnacle", "Pinnacle", [Outcome("PSG", 1.95), Outcome("Lyon", 1.95)]),
        "winamax_fr": _book("winamax_fr", "Winamax", [Outcome("PSG", 2.20), Outcome("Lyon", 1.75)]),
    }, hours_ahead=-0.5, sport="tennis_atp")
    res = scan_events([ev_past], cfg, NOW)
    assert res.opportunities == []
    assert ("m1", "h2h", "") in res.fair_lines

    # Cote > max_odds -> rejetée
    cfg.strategy.max_odds = 5.0
    ev_high = _match({
        "pinnacle": _book("pinnacle", "Pinnacle", [Outcome("PSG", 1.18), Outcome("Lyon", 5.80)]),
        "winamax_fr": _book("winamax_fr", "Winamax", [Outcome("PSG", 1.12), Outcome("Lyon", 6.80)]),
    }, sport="tennis_atp")
    res_h = scan_events([ev_high], cfg, NOW)
    assert res_h.opportunities == []
    assert res_h.rejected.get("odds_out_of_range", 0) >= 1


def test_spreads_market_detection() -> None:
    cfg = Config()
    ev = _match({
        "pinnacle": _book("pinnacle", "Pinnacle", [Outcome("PSG", 1.92, -1.5), Outcome("Lyon", 1.95, 1.5)], market="spreads"),
        "unibet_fr": _book("unibet_fr", "Unibet", [Outcome("PSG", 2.10, -1.5), Outcome("Lyon", 1.72, 1.5)], market="spreads"),
    }, sport="basketball_nba")
    res = scan_events([ev], cfg, NOW)
    assert len(res.opportunities) == 1
    assert res.opportunities[0].market == "spreads"
    assert res.opportunities[0].point == -1.5
    assert res.opportunities[0].selection_label == "PSG (-1,5)"
