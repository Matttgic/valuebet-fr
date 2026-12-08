"""Tests du client The Odds API, de la configuration, de la persistance et du pipeline complet."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from valuebet import __main__ as cli
from valuebet import config as cfg_mod
from valuebet import runner
from valuebet.sources.theoddsapi import AuthError, QuotaExceeded, TheOddsApi, parse_event
from valuebet.state import State, load_json, save_json

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


def test_theoddsapi_retries_quota_and_errors() -> None:
    attempts = 0

    def flaky_transport(url: str, timeout: float):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return 500, {}, b"internal error"
        if attempts == 2:
            return 429, {}, b"rate limit"
        return 200, {"x-requests-remaining": "480", "x-requests-used": "20", "x-requests-last": "2"}, b'[{"key":"soccer_epl"}]'

    client = TheOddsApi("secret-key", transport=flaky_transport, sleep=lambda _: None)
    data = client.sports()
    assert attempts == 3
    assert data == [{"key": "soccer_epl"}]
    assert client.quota.remaining == 480
    assert client.credits_spent == 2

    # 401 clé invalide
    c_auth = TheOddsApi("bad", transport=lambda u, t: (401, {}, b"Invalid API key"), sleep=lambda _: None)
    with pytest.raises(AuthError):
        c_auth.sports()

    # 401 quota dépassé
    c_quota = TheOddsApi("ok", transport=lambda u, t: (401, {}, b"Usage quota has been reached"), sleep=lambda _: None)
    with pytest.raises(QuotaExceeded):
        c_quota.sports()


def test_parse_event_ignores_malformed_outcomes() -> None:
    raw = {
        "id": "e42",
        "sport_key": "soccer_epl",
        "sport_title": "Premier League",
        "commence_time": "2026-12-09T20:00:00Z",
        "home_team": "Arsenal",
        "away_team": "Chelsea",
        "bookmakers": [
            {
                "key": "pinnacle",
                "title": "Pinnacle",
                "last_update": "2026-12-08T11:55:00Z",
                "markets": [
                    {
                        "key": "h2h",
                        "outcomes": [
                            {"name": "Arsenal", "price": 1.95},
                            {"name": "Broken", "price": 0.5},  # ignoré
                            {"name": "Chelsea", "price": 2.00},
                        ],
                    }
                ],
            }
        ],
    }
    ev = parse_event(raw)
    assert ev is not None
    assert len(ev.books["pinnacle"].markets["h2h"].outcomes) == 2
    assert parse_event({"id": "bad"}) is None


def test_state_atomic_write_and_corrupt_recovery(tmp_path: Path) -> None:
    p = tmp_path / "data.json"
    save_json(p, {"a": 1})
    assert load_json(p, {}) == {"a": 1}

    p.write_text("{corrupt json", encoding="utf-8")
    assert load_json(p, {"fallback": True}) == {"fallback": True}
    assert (tmp_path / "data.json.corrupt").exists()

    st = State(tmp_path / "state")
    st.history.append({"ts": "2026-12-08T12:00:00Z", "count": 3, "avg_ev": 0.04})
    st.save()
    st2 = State(tmp_path / "state")
    assert len(st2.history) == 1


def test_config_validation_and_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bad = tmp_path / "bad.toml"
    bad.write_text('[strategy]\ndevig = "unknown"\n', encoding="utf-8")
    with pytest.raises(cfg_mod.ConfigError):
        cfg_mod.load(bad)

    overlap = tmp_path / "overlap.toml"
    overlap.write_text('[strategy]\nreference_books = ["winamax_fr"]\ntarget_books = ["winamax_fr"]\n', encoding="utf-8")
    with pytest.raises(cfg_mod.ConfigError):
        cfg_mod.load(overlap)

    good = tmp_path / "good.toml"
    good.write_text('[staking]\nbankroll = 500\n', encoding="utf-8")
    monkeypatch.setenv("ODDS_API_KEY", "k_test")
    monkeypatch.setenv("NTFY_TOPIC", "my-topic")
    cfg = cfg_mod.load(good)
    assert cfg.staking.bankroll == 500.0
    assert cfg.api.api_key == "k_test"
    assert cfg.alerts.ntfy_topic == "my-topic"


def test_end_to_end_run_api_with_mock_transport(tmp_path: Path) -> None:
    cfg = cfg_mod.Config()
    cfg.api.api_key = "test-key"
    cfg.api.sports = ["soccer_france_ligue_one"]
    cfg.paths.state_dir = str(tmp_path / "state")
    cfg.paths.web_data_dir = str(tmp_path / "web_data")
    cfg.alerts.ntfy_topic = "test-ntfy"

    start = (NOW + timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    fresh = (NOW - timedelta(minutes=1)).isoformat().replace("+00:00", "Z")

    def transport(url: str, timeout: float):
        if "/v4/sports?" in url:
            return 200, {}, json.dumps([{"key": "soccer_france_ligue_one", "active": True}]).encode()
        if "/events?" in url:
            return 200, {}, json.dumps([{"id": "ev99", "commence_time": start}]).encode()
        if "/odds?" in url:
            payload = [{
                "id": "ev99", "sport_key": "soccer_france_ligue_one", "sport_title": "Ligue 1",
                "commence_time": start, "home_team": "PSG", "away_team": "Lyon",
                "bookmakers": [
                    {"key": "pinnacle", "title": "Pinnacle", "last_update": fresh,
                     "markets": [{"key": "h2h", "last_update": fresh, "outcomes": [
                         {"name": "PSG", "price": 1.98}, {"name": "Draw", "price": 3.60}, {"name": "Lyon", "price": 4.10}
                     ]}]},
                    {"key": "winamax_fr", "title": "Winamax", "last_update": fresh,
                     "markets": [{"key": "h2h", "last_update": fresh, "outcomes": [
                         {"name": "PSG", "price": 2.18}, {"name": "Draw", "price": 3.30}, {"name": "Lyon", "price": 3.40}
                     ]}]},
                ],
            }]
            return 200, {"x-requests-remaining": "499", "x-requests-used": "1", "x-requests-last": "1"}, json.dumps(payload).encode()
        return 404, {}, b"not found"

    sent_urls: list[str] = []
    client = TheOddsApi("test-key", transport=transport, sleep=lambda _: None)
    rep = runner.run_api(cfg, now=NOW, client=client, send_alerts=True,
                         poster=lambda u, b, h: (sent_urls.append(u) or 200))

    assert rep.opportunities == 1
    assert rep.alerts_sent == 1
    assert rep.newly_tracked == 1
    assert rep.quota_remaining == 499
    assert len(sent_urls) == 1

    opps_json = json.loads((tmp_path / "web_data" / "opportunities.json").read_text(encoding="utf-8"))
    perf_json = json.loads((tmp_path / "web_data" / "performance.json").read_text(encoding="utf-8"))
    # Vérification stricte du contrat de données
    for key in ("schema", "generated_at", "source", "next_scan_at", "quota", "config", "stats",
                "opportunities", "bookmakers", "history"):
        assert key in opps_json
    assert opps_json["source"] == "the-odds-api"
    assert perf_json["summary"]["n_alerts"] == 1


def test_cli_demo_and_backtest(tmp_path: Path) -> None:
    rc = cli.main(["demo", "--seed", "7", "--state-dir", str(tmp_path / "st"), "--web-data-dir", str(tmp_path / "wd")])
    assert rc == 0
    opps = json.loads((tmp_path / "wd" / "opportunities.json").read_text(encoding="utf-8"))
    perf = json.loads((tmp_path / "wd" / "performance.json").read_text(encoding="utf-8"))
    assert opps["source"] == "demo"
    assert opps["stats"]["opportunities"] >= 5
    assert perf["summary"]["n_alerts"] >= 50
    assert cli.main(["backtest", "--days", "10", "--seed", "7"]) == 0
