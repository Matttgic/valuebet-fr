"""Tests unitaires 100 % hors-ligne des collecteurs directs (Pinnacle, FDJ, Betclic, NetBet)
et du moteur d'appariement cross-bookmaker (`matcher.py`)."""

from __future__ import annotations

import json
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from valuebet import config as cfg_mod
from valuebet import runner
from valuebet.models import BookMarket, BookOdds, Event, Outcome
from valuebet.sources import betclic_direct, matcher, netbet_direct, parionssport_fdj, pinnacle_direct

NOW = datetime(2026, 12, 8, 16, 0, tzinfo=timezone.utc)


def test_pinnacle_american_to_decimal_and_parse_sport() -> None:
    assert pinnacle_direct.american_to_decimal(135) == pytest.approx(2.35)
    assert pinnacle_direct.american_to_decimal(-100) == pytest.approx(2.0)
    assert pinnacle_direct.american_to_decimal(-308) == pytest.approx(1.3247, abs=1e-4)
    assert pinnacle_direct.american_to_decimal(0) is None

    matchups = [
        {
            "id": 1001, "type": "matchup", "isLive": False, "parentId": None,
            "startTime": "2026-12-08T20:00:00Z",
            "league": {"name": "UEFA - Champions League"},
            "participants": [{"alignment": "home", "name": "Aston Villa"}, {"alignment": "away", "name": "Paris Saint-Germain"}],
        },
        # Matchup Corners dérivé -> doit être ignoré !
        {
            "id": 1002, "type": "matchup", "isLive": False, "parentId": 1001,
            "startTime": "2026-12-08T20:00:00Z",
            "league": {"name": "UEFA - Champions League Corners"},
            "participants": [{"alignment": "home", "name": "Aston Villa"}, {"alignment": "away", "name": "Paris Saint-Germain"}],
        },
        # Matchup Live -> ignoré
        {
            "id": 1003, "type": "matchup", "isLive": True, "parentId": None,
            "startTime": "2026-12-08T15:00:00Z",
            "league": {"name": "UEFA - Champions League"},
            "participants": [{"alignment": "home", "name": "A"}, {"alignment": "away", "name": "B"}],
        },
    ]
    markets = [
        {"matchupId": 1001, "period": 0, "status": "open", "type": "moneyline", "isAlternate": False,
         "limits": [{"amount": 2000}], "prices": [
             {"designation": "home", "price": 270}, {"designation": "draw", "price": 295}, {"designation": "away", "price": -102}
         ]},
        {"matchupId": 1001, "period": 0, "status": "open", "type": "total", "isAlternate": False,
         "limits": [{"amount": 1000}], "prices": [
             {"designation": "over", "points": 2.5, "price": -115}, {"designation": "under", "points": 2.5, "price": 100}
         ]},
        {"matchupId": 1001, "period": 0, "status": "open", "type": "spread", "isAlternate": False,
         "limits": [{"amount": 1000}], "prices": [
             {"designation": "home", "points": 0.5, "price": -110}, {"designation": "away", "points": -0.5, "price": -105}
         ]},
        # Période 1 (mi-temps) -> ignorée
        {"matchupId": 1001, "period": 1, "status": "open", "type": "moneyline", "isAlternate": False,
         "prices": [{"designation": "home", "price": 100}, {"designation": "away", "price": 100}]},
    ]
    evs = pinnacle_direct.parse_sport("soccer", matchups, markets, now=NOW)
    assert len(evs) == 1
    ev = evs[0]
    assert ev.id == "pin_1001"
    assert set(ev.books["pinnacle"].markets) == {"h2h", "totals", "spreads"}
    assert len(ev.books["pinnacle"].markets["h2h"].outcomes) == 3


def test_fdj_sqlite_excludes_team_totals_and_parses_all_markets() -> None:
    with tempfile.NamedTemporaryFile(suffix=".sqlite") as tf:
        con = sqlite3.connect(tf.name)
        con.executescript("""
            CREATE TABLE info (created_ts INTEGER);
            CREATE TABLE sports (sport_id INTEGER, sport TEXT);
            CREATE TABLE comp (comp_id INTEGER, comp TEXT, sport_ref INTEGER);
            CREATE TABLE offer_1n2 (event_id INTEGER, start_ts INTEGER, match TEXT, comp_ref INTEGER);
            CREATE TABLE market (event_id INTEGER, market_id INTEGER, pari_type_ref INTEGER, lib TEXT, handicap TEXT, status_ref INTEGER);
            CREATE TABLE buttons (market_id INTEGER, lib TEXT, team TEXT, cote REAL);

            INSERT INTO info VALUES (1796745600);
            INSERT INTO sports VALUES (100, 'Football'), (601600, 'Basketball');
            INSERT INTO comp VALUES (1, 'Champions League', 100), (2, 'NBA', 601600);
            INSERT INTO offer_1n2 VALUES (10, 1796760000, 'Aston Villa-Paris SG', 1);
            INSERT INTO offer_1n2 VALUES (11, 1796760000, 'LA Lakers-GS Warriors', 2);

            -- 1/N/2
            INSERT INTO market VALUES (10, 100, 1, '1/N/2', NULL, 1);
            INSERT INTO buttons VALUES (100, '1', 'Aston Villa', 3.60), (100, 'N', 'N', 3.80), (100, '2', 'Paris SG', 2.05);

            -- Match total (DOIT être gardé)
            INSERT INTO market VALUES (10, 101, 7, 'Plus/Moins', '2,5 buts (Temps Réglementaire)', 1);
            INSERT INTO buttons VALUES (101, 'Plus 2.5', 'Plus 2.5', 1.85), (101, 'Moins 2.5', 'Moins 2.5', 1.80);

            -- Team total (DOIT être EXCLU pour ne jamais créer de faux +300 % EV !)
            INSERT INTO market VALUES (10, 102, 7, 'Plus/Moins Aston Villa', '2,5 buts (Temps Réglementaire)', 1);
            INSERT INTO buttons VALUES (102, 'Plus 2,5', 'Plus 2,5', 6.50), (102, 'Moins 2,5', 'Moins 2,5', 1.05);

            -- Basketball Face à Face + Handicap points
            INSERT INTO market VALUES (11, 200, 20, 'Face à Face', '(Match)', 1);
            INSERT INTO buttons VALUES (200, '1', 'LA Lakers', 1.75), (200, '2', 'GS Warriors', 2.05);
            INSERT INTO market VALUES (11, 201, 66, 'Face à Face H Match', '(Match)', 1);
            INSERT INTO buttons VALUES (201, 'LA Lakers [-3,5]', 'LA Lakers [-3,5]', 1.90), (201, 'GS Warriors [+3,5]', 'GS Warriors [+3,5]', 1.80);
        """)
        con.commit()
        con.close()
        db_bytes = Path(tf.name).read_bytes()

    raw = parionssport_fdj.parse_sqlite_bytes(db_bytes, now=NOW)
    assert len(raw) == 2
    by_home = {r.home: r for r in raw}
    fb = by_home["Aston Villa"]
    assert set(fb.markets) == {"h2h", "totals"}
    # Vérifie que le team total @ 6.50 a bien été exclu : il ne reste que 2 outcomes (Over 2.5 @ 1.85, Under 2.5 @ 1.80)
    assert len(fb.markets["totals"].outcomes) == 2
    assert {o.price for o in fb.markets["totals"].outcomes} == {1.85, 1.80}

    bk = by_home["LA Lakers"]
    assert set(bk.markets) == {"h2h", "spreads"}


def test_betclic_and_netbet_parsers_and_403_stop() -> None:
    ng_payload = {
        "grpc:1": {
            "response": {
                "payload": {
                    "matches": [
                        {
                            "matchId": "99",
                            "isLive": False,
                            "matchDateUtc": "2026-12-08T20:00:00Z",
                            "contestants": [{"name": "FC Barcelone"}, {"name": "Man. City"}],
                            "competition": {"name": "Ligue des Champions", "sport": {"code": "football"}},
                            "market": {
                                "name": "Résultat du match (t. rég)",
                                "mainSelections": [
                                    {"name": "FC Barcelone", "odds": 2.15, "status": 1},
                                    {"name": "Nul", "odds": 4.30, "status": 1},
                                    {"name": "Man. City", "odds": 3.10, "status": 1},
                                ],
                            },
                        }
                    ]
                }
            }
        }
    }
    html = f'<html><script id="ng-state" type="application/json">{json.dumps(ng_payload)}</script></html>'
    bc = betclic_direct.parse_html(html, "soccer", now=NOW)
    assert len(bc) == 1
    assert bc[0].home == "FC Barcelone"
    assert len(bc[0].markets["h2h"].outcomes) == 3

    # Arrêt propre dès le premier 403 sans réessayer les pages suivantes
    calls = 0

    def blocked(url: str, timeout: float):
        nonlocal calls
        calls += 1
        return 403, b"Forbidden"

    evs, errs = betclic_direct.fetch([("a", "soccer"), ("b", "soccer")], delay_s=0.0, transport=blocked, sleep=lambda _: None)
    assert evs == [] and calls == 1 and any("403" in e for e in errs)

    # NetBet SSR parser
    nb_html = (
        '"Aston Villa \\u002F Paris SG",url:"\\u002Fevenement\\u002F1",start:"2026-12-08T21:00:00.000+01:00",'
        'choices:{question:{label:"Qui va gagner le match ?"},choices:['
        '{id:1,odd:3.65,actor:{label:"Aston Villa"}},'
        '{id:2,odd:3.80,actor:{label:"Nul"}},'
        '{id:3,odd:2.05,actor:{label:"Paris SG"}}]}'
    )
    nb = netbet_direct.parse_html(nb_html, "soccer", now=NOW)
    assert len(nb) == 1
    assert nb[0].away == "Paris SG"
    assert [o.price for o in nb[0].markets["h2h"].outcomes] == [3.65, 3.80, 2.05]


def test_matcher_aliases_tennis_and_strict_guards() -> None:
    # Alias bilingues FR <-> EN
    assert matcher.team_similarity("Paris Saint-Germain", "Paris SG", "soccer") == 1.0
    assert matcher.team_similarity("Barcelona", "FC Barcelone", "soccer") == 1.0
    assert matcher.team_similarity("Manchester City", "Man. City", "soccer") == 1.0
    assert matcher.team_similarity("Carlos Alcaraz", "C. Alcaraz", "tennis") >= 0.90

    # Gardes stricts anti-faux-appariement (Femmes / U21 / B)
    assert matcher.team_similarity("Paris Saint-Germain", "Paris SG (W)", "soccer") == 0.0
    assert matcher.team_similarity("Real Madrid", "Real Madrid U19", "soccer") == 0.0
    assert matcher.team_similarity("Barcelona", "Barcelona B", "soccer") == 0.0

    start = NOW + timedelta(hours=4)
    ref = Event(
        "pin_1", "soccer_ucl", "Champions League", start, "Barcelona", "Manchester City",
        {"pinnacle": BookOdds("pinnacle", "Pinnacle", NOW, {
            "h2h": BookMarket("h2h", [Outcome("Barcelona", 2.00), Outcome("Draw", 4.10), Outcome("Manchester City", 3.40)], NOW)
        })},
    )
    raw_good = matcher.RawBookEvent(
        "soccer", "LDC", start + timedelta(minutes=5), "FC Barcelone", "Man. City",
        "betclic_fr", "Betclic",
        {"h2h": BookMarket("h2h", [Outcome("FC Barcelone", 2.18), Outcome("Draw", 4.00), Outcome("Man. City", 3.10)], NOW)},
        NOW,
    )
    # Écart horaire > 90 min -> rejeté
    raw_late = matcher.RawBookEvent(
        "soccer", "LDC", start + timedelta(hours=3), "FC Barcelone", "Man. City",
        "netbet_fr", "NetBet",
        {"h2h": BookMarket("h2h", [Outcome("FC Barcelone", 2.50), Outcome("Draw", 3.90), Outcome("Man. City", 3.00)], NOW)},
        NOW,
    )
    merged, stats = matcher.merge_into_reference([ref], [raw_good, raw_late])
    assert stats == {"betclic_fr": 1}
    assert "betclic_fr" in merged[0].books
    assert "netbet_fr" not in merged[0].books

    # Pipeline complet run_direct() avec événements injectés (sans réseau)
    cfg = cfg_mod.Config()
    cfg.paths.state_dir = str(Path(tempfile.mkdtemp()) / "st")
    cfg.paths.web_data_dir = str(Path(tempfile.mkdtemp()) / "wd")
    rep = runner.run_direct(cfg, now=NOW, send_alerts=False, events_override=merged)
    assert rep.source == "direct"
    assert rep.opportunities == 1
    assert rep.newly_tracked == 1
    out = json.loads((Path(cfg.paths.web_data_dir) / "opportunities.json").read_text(encoding="utf-8"))
    assert out["source"] == "direct"
    assert out["opportunities"][0]["bookmaker"] == "betclic_fr"
    assert out["opportunities"][0]["ev"] > 0.05


def test_unibet_ssr_parser_timers_and_403_stop() -> None:
    from valuebet.sources import unibet_direct

    # Horaires Paris -> UTC (CET = UTC+1 en décembre)
    t_today = unibet_direct.parse_french_timer("Aujourd'hui à 21h00", NOW)
    assert t_today == datetime(2026, 12, 8, 20, 0, tzinfo=timezone.utc)
    t_tomorrow = unibet_direct.parse_french_timer("Demain à 02h15", NOW)
    assert t_tomorrow == datetime(2026, 12, 9, 1, 15, tzinfo=timezone.utc)
    t_next_yr = unibet_direct.parse_french_timer("Le 02/01 à 15h00", NOW)
    assert t_next_yr == datetime(2027, 1, 2, 14, 0, tzinfo=timezone.utc)

    html = """
    <psel-event-live><span class="psel-opponent__name">LiveA</span><span class="psel-opponent__name">LiveB</span></psel-event-live>
    <psel-event-main class="psel-event">
      <p class="psel-event-info__competition">Premier League</p>
      <time class="psel-timer">Le 12/12 à 16h00</time>
      <span class="psel-opponent__name">Fulham</span>
      <span class="psel-opponent__name">Brentford</span>
      <span class="psel-outcome__label">Fulham</span><span class="psel-outcome__data">2,80</span>
      <span class="psel-outcome__label">N</span><span class="psel-outcome__data">3,30</span>
      <span class="psel-outcome__label">Brentford</span><span class="psel-outcome__data">2,10</span>
    </psel-event-main>
    <psel-event-main class="psel-event">
      <p class="psel-event-info__competition">Ligue 1</p>
      <time class="psel-timer">Le 12/12 à 21h00</time>
      <p class="psel-bet-option">Vainqueur</p>
      <span class="psel-opponent__name">Ligue 1 2026/27</span>
    </psel-event-main>
    """
    evs = unibet_direct.parse_html(html, "soccer", now=NOW)
    assert len(evs) == 1
    assert evs[0].book_key == "unibet_fr"
    assert evs[0].home == "Fulham" and evs[0].away == "Brentford"
    assert evs[0].commence_time == datetime(2026, 12, 12, 15, 0, tzinfo=timezone.utc)
    assert [o.price for o in evs[0].markets["h2h"].outcomes] == [2.80, 3.30, 2.10]

    calls = 0

    def blocked(url: str, timeout: float):
        nonlocal calls
        calls += 1
        return 403, b"Forbidden"

    out, errs = unibet_direct.fetch([("a", "soccer"), ("b", "soccer")], delay_s=0.0, transport=blocked, sleep=lambda _: None)
    assert out == [] and calls == 1 and any("403" in e for e in errs)


def test_netbet_odds_display_totals_spreads_and_nul_guard() -> None:
    # Teste le cas Nuxt minifié (`odd:j` + `oddsDisplay:"2.00"`) + totals + handicap 2 choix
    nb_html = (
        '{id:12534511,label:"Orlen Wisla Plock \\u002F Füchse Berlin",start:"2026-12-10T18:45:00.000+01:00",'
        'choices:{question:{label:"Qui va gagner le match ?"},choices:['
        '{id:1,odd:1.98,actor:{label:"Orlen Wisla Plock"},oddsDisplay:"1.98"},'
        '{id:2,odd:7.25,actor:{label:"Nul"},oddsDisplay:"7.25"},'
        '{id:3,odd:j,actor:{label:"Füchse Berlin"},oddsDisplay:"2.00"}]},'
        'bets:[{question:{label:"Plus ou moins de buts ?"},choices:['
        '{id:4,odd:1.85,actor:{label:"Plus de 2.5"},oddsDisplay:"1.85"},'
        '{id:5,odd:1.90,actor:{label:"Moins de 2.5"},oddsDisplay:"1.90"}]},'
        '{question:{label:"Handicap 2 choix - Qui va gagner le match ?"},choices:['
        '{id:6,odd:1.51,actor:{label:"(+0.5) Orlen Wisla Plock"},oddsDisplay:"1.51"},'
        '{id:7,odd:2.05,actor:{label:"(-0.5) Füchse Berlin"},oddsDisplay:"2.05"}]}]}'
    )
    evs = netbet_direct.parse_html(nb_html, "handball", now=NOW)
    assert len(evs) == 1
    ev = evs[0]
    assert set(ev.markets) == {"h2h", "totals", "spreads"}
    # Les 3 issues doivent être présentes avec Füchse Berlin = 2.00 (jamais Nul 7.25 sur Füchse Berlin !)
    h2h_map = {o.name: o.price for o in ev.markets["h2h"].outcomes}
    assert h2h_map == {"Orlen Wisla Plock": 1.98, "Draw": 7.25, "Füchse Berlin": 2.00}
    assert {(o.name, o.point): o.price for o in ev.markets["totals"].outcomes} == {
        ("Over", 2.5): 1.85,
        ("Under", 2.5): 1.90,
    }
    assert {(o.name, o.point): o.price for o in ev.markets["spreads"].outcomes} == {
        ("Orlen Wisla Plock", 0.5): 1.51,
        ("Füchse Berlin", -0.5): 2.05,
    }


def test_espn_scoreboard_parsing_and_fuzzy_settlement() -> None:
    from valuebet import tracker as tr
    from valuebet.sources import espn_scores

    payload = {
        "events": [
            {
                "date": "2026-12-08T00:00Z",
                "competitions": [
                    {
                        "status": {"type": {"completed": True}},
                        "competitors": [
                            {"homeAway": "home", "team": {"displayName": "Atlanta Hawks"}, "score": "114"},
                            {"homeAway": "away", "team": {"displayName": "Boston Celtics"}, "score": "109"},
                        ],
                    }
                ],
            },
            {
                "date": "2026-12-08T18:00Z",
                "competitions": [
                    {
                        "status": {"type": {"completed": False}},
                        "competitors": [
                            {"homeAway": "home", "team": {"displayName": "Team A"}, "score": "1"},
                            {"homeAway": "away", "team": {"displayName": "Team B"}, "score": "0"},
                        ],
                    }
                ],
            },
        ]
    }
    finished = espn_scores.parse_scoreboard(payload, "basketball")
    assert len(finished) == 1
    assert finished[0].home == "Atlanta Hawks" and finished[0].home_score == 114.0

    tracked = {
        "b1": {
            "id": "b1",
            "sport_key": "basketball_nba",
            "home": "ATL Hawks",
            "away": "BOS Celtics",
            "commence_time": "2026-12-08T00:10:00Z",
            "market": "h2h",
            "market_label": "Vainqueur",
            "selection": "ATL Hawks",
            "point": None,
            "odds": 2.50,
            "result": "pending",
            "profit": None,
        },
        "b2": {
            "id": "b2",
            "sport_key": "basketball_nba",
            "home": "ATL Hawks",
            "away": "BOS Celtics",
            "commence_time": "2026-12-08T00:10:00Z",
            "market": "totals",
            "market_label": "Plus/Moins 225.5",
            "selection": "Over",
            "point": 225.5,
            "odds": 1.95,
            "result": "pending",
            "profit": None,
        },
    }
    settled = tr.apply_matched_scores(tracked, finished)
    assert settled == 2
    assert tracked["b1"]["result"] == "won" and tracked["b1"]["profit"] == pytest.approx(1.5)
    assert tracked["b2"]["result"] == "lost" and tracked["b2"]["profit"] == -1.0


def test_engine_nhl_3way_target_does_not_poison_pinnacle_2way() -> None:
    from valuebet import engine

    start = NOW + timedelta(hours=4)
    ev = Event(
        "pin_nhl_1",
        "icehockey_nhl",
        "NHL",
        start,
        "Carolina Hurricanes",
        "New York Rangers",
        {
            "pinnacle": BookOdds(
                "pinnacle",
                "Pinnacle",
                NOW,
                {"h2h": BookMarket("h2h", [Outcome("Carolina Hurricanes", 1.55), Outcome("New York Rangers", 2.60)], NOW)},
            ),
            # Unibet propose 1N2 temps rég. (3 issues) sur le même match
            "unibet_fr": BookOdds(
                "unibet_fr",
                "Unibet",
                NOW,
                {
                    "h2h": BookMarket(
                        "h2h",
                        [
                            Outcome("Carolina Hurricanes", 1.80),
                            Outcome("Draw", 4.30),
                            Outcome("New York Rangers", 3.50),
                        ],
                        NOW,
                    )
                },
            ),
            # NetBet propose OT inclus (2 issues) avec une vraie value bet sur NY Rangers
            "netbet_fr": BookOdds(
                "netbet_fr",
                "NetBet",
                NOW,
                {"h2h": BookMarket("h2h", [Outcome("Carolina Hurricanes", 1.48), Outcome("New York Rangers", 2.85)], NOW)},
            ),
        },
    )
    cfg = cfg_mod.Config()
    res = engine.scan_events([ev], cfg, NOW)
    assert len(res.opportunities) == 1
    assert res.opportunities[0].bookmaker == "netbet_fr"
    assert res.opportunities[0].selection == "New York Rangers"
    assert res.opportunities[0].ev > 0.04

