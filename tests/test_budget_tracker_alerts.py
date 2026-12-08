"""Tests du planificateur de quota, du suivi CLV/règlement et des alertes."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from valuebet import alerts as al
from valuebet import budget
from valuebet import tracker as tr
from valuebet.config import Config
from valuebet.engine import FairLine
from valuebet.models import Opportunity

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


# -- Budget scheduler -----------------------------------------------------------------------
def test_days_until_reset_and_daily_budget() -> None:
    assert budget.days_until_reset(datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc), 1) == pytest.approx(17.0)
    assert budget.days_until_reset(datetime(2026, 12, 31, 23, 0, tzinfo=timezone.utc), 1) == pytest.approx(0.25)
    b = budget.daily_budget(remaining=200, now=datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc),
                            reset_day=1, monthly_quota=500, reserve_pct=0.05)
    # usable = 200 - 25 = 175 sur 10 jours = 17.5/j
    assert b == pytest.approx(17.5)


def test_plan_prioritizes_imminent_and_respects_budget_and_cooldown() -> None:
    upcoming = {
        "soccer_l1": [NOW + timedelta(minutes=30), NOW + timedelta(hours=3)],
        "nba": [NOW + timedelta(hours=8)],
        "nhl": [NOW + timedelta(hours=100)],  # trop loin (> 72h)
        "empty": [],
    }
    last_scan = {"nba": (NOW - timedelta(minutes=15)).isoformat().replace("+00:00", "Z")}  # intervalle 1h -> pas dû
    selected, full = budget.plan(
        upcoming, last_scan, NOW, cost_per_sport={"soccer_l1": 1, "nba": 1, "nhl": 1}, budget_left=1.0, max_sports=5
    )
    assert [p.sport for p in selected] == ["soccer_l1"]
    by_s = {p.sport: p for p in full}
    assert by_s["nba"].due is False
    assert by_s["nhl"].due is False
    assert by_s["empty"].due is False


# -- Tracker & settlement -------------------------------------------------------------------
def _opp(oid: str = "id1", odds: float = 2.10, ev: float = 0.07, grade: str = "A", suspect: bool = False,
         flags: list[str] | None = None, home: str = "PSG <FC>") -> Opportunity:
    return Opportunity(
        id=oid, sport_key="soccer_france_ligue_one", sport_title="Ligue 1", sport_group="Football",
        event_id="ev1", home=home, away="Lyon & Co", commence_time=NOW + timedelta(hours=2),
        market="h2h", market_label="1N2", selection=home, selection_label=f"{home} gagne", point=None,
        bookmaker="winamax_fr", bookmaker_title="Winamax", bookmaker_url="https://winamax.fr",
        odds=odds, fair_prob=0.51, fair_odds=1.96, ev=ev, robust=True,
        ev_by_method={"power": ev, "shin": ev, "multiplicative": ev, "additive": ev},
        kelly=0.015, stake=15.0, grade=grade, score=85, suspect=suspect, flags=flags or [],
        reference={"books": ["pinnacle"], "odds": {}, "margin": 0.025, "method": "power", "age_s": 30},
        other_books=[], first_seen=NOW, odds_updated_at=NOW,
    )


def test_tracker_closing_clv_and_settlement() -> None:
    tracked: dict[str, dict] = {}
    opp = _opp(home="PSG")
    assert tr.track(tracked, opp, "", NOW) is True
    assert tr.track(tracked, opp, "", NOW) is False  # idempotent

    # Mise à jour de clôture avant coup d'envoi
    fair = FairLine("ev1", "h2h", "", {"PSG": None, "Draw": None, "Lyon & Co": None},
                    ["Draw", "Lyon & Co", "PSG"],
                    {"power": {"PSG": 0.55, "Draw": 0.25, "Lyon & Co": 0.20}},
                    ["pinnacle"], {}, 0.025, 10.0)
    assert tr.update_closing(tracked, {("ev1", "h2h", ""): fair}, "power", NOW + timedelta(hours=1)) == 1
    assert tr.clv_of(tracked["id1"]) == pytest.approx(2.10 * 0.55 - 1.0)

    # Après coup d'envoi, la cote de clôture ne doit PLUS être écrasée
    fair_after = FairLine("ev1", "h2h", "", {}, ["PSG"], {"power": {"PSG": 0.90}}, ["pinnacle"], {}, 0.02, 5.0)
    assert tr.update_closing(tracked, {("ev1", "h2h", ""): fair_after}, "power", NOW + timedelta(hours=3)) == 0
    assert tracked["id1"]["closing_fair_prob"] == pytest.approx(0.55)

    # Règlement via /scores
    scores = [{"id": "ev1", "completed": True, "scores": [{"name": "PSG", "score": "2"}, {"name": "Lyon & Co", "score": "1"}]}]
    assert tr.apply_scores(tracked, scores) == 1
    assert tracked["id1"]["result"] == "won"
    assert tracked["id1"]["profit"] == pytest.approx(1.10)

    perf = tr.performance(tracked, bankroll=1000.0, now=NOW + timedelta(hours=4))
    assert perf["summary"]["n_alerts"] == 1
    assert perf["summary"]["n_settled"] == 1
    assert perf["summary"]["flat_profit"] == pytest.approx(1.10)
    assert perf["summary"]["pct_beat_close"] == pytest.approx(1.0)
    assert len(perf["equity"]) == 1


@pytest.mark.parametrize(
    ("market", "sel", "pt", "scores", "three_way", "expected"),
    [
        ("h2h", "PSG", None, {"PSG": 1, "Lyon": 1}, True, "lost"),
        ("h2h", "PSG", None, {"PSG": 1, "Lyon": 1}, False, "void"),
        ("h2h", "Draw", None, {"PSG": 1, "Lyon": 1}, True, "won"),
        ("totals", "Over", 2.5, {"PSG": 2, "Lyon": 1}, False, "won"),
        ("totals", "Over", 2.0, {"PSG": 1, "Lyon": 1}, False, "void"),
        ("totals", "Under", 2.5, {"PSG": 1, "Lyon": 0}, False, "won"),
        ("spreads", "PSG", -1.5, {"PSG": 2, "Lyon": 0}, False, "won"),
        ("spreads", "PSG", -1.0, {"PSG": 1, "Lyon": 0}, False, "void"),
        ("spreads", "PSG", -0.25, {"PSG": 1, "Lyon": 1}, False, "half_lost"),
        ("spreads", "PSG", +0.25, {"PSG": 1, "Lyon": 1}, False, "half_won"),
    ],
)
def test_settle_outcome_matrix(market: str, sel: str, pt: float | None, scores: dict[str, float],
                               three_way: bool, expected: str) -> None:
    assert tr.settle_outcome(market, sel, pt, "PSG", "Lyon", scores, three_way=three_way) == expected


# -- Alerts ---------------------------------------------------------------------------------
def test_alerts_dedup_reping_and_escaping() -> None:
    cfg = Config()
    cfg.alerts.telegram_bot_token = "tok"
    cfg.alerts.telegram_chat_id = "123"
    cfg.alerts.discord_webhook_url = "https://discord.example/hook"
    cfg.alerts.ntfy_topic = "test-topic"

    good = _opp("a", odds=2.10, ev=0.05)
    suspect = _opp("b", odds=3.50, ev=0.35, suspect=True)
    grade_c = _opp("c", odds=2.10, ev=0.05, grade="C")
    stale = _opp("d", odds=2.10, ev=0.05, flags=["stale_target"])

    sent: dict[str, dict] = {}
    picked = al.select_new([good, suspect, grade_c, stale], sent, cfg, NOW)
    assert [o.id for o in picked] == ["a"]

    calls: list[tuple[str, bytes, dict[str, str]]] = []

    def fake_post(url: str, body: bytes, headers: dict[str, str]) -> int:
        calls.append((url, body, headers))
        return 200

    stats = al.send_all(picked, cfg, NOW, post=fake_post)
    assert stats == {"telegram": 1, "discord": 1, "ntfy": 1}
    # Échappement HTML vérifié sur Telegram (PSG <FC> -> PSG &lt;FC&gt;)
    tg_body = calls[0][1].decode()
    assert "PSG+%26lt%3BFC%26gt%3B" in tg_body or "%26lt%3BFC%26gt%3B" in tg_body
    # Discord JSON valide
    discord_payload = json.loads(calls[1][1].decode())
    assert "PSG <FC>" in discord_payload["content"]

    al.mark_sent(sent, picked, NOW)
    # Même EV -> dédoublonné
    assert al.select_new([good], sent, cfg, NOW) == []
    # EV nettement améliorée (+3 pts) -> ré-alerté
    better = _opp("a", odds=2.25, ev=0.08)
    assert [o.id for o in al.select_new([better], sent, cfg, NOW)] == ["a"]
