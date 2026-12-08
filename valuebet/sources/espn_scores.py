"""Collecteur gratuit des scores finaux via l'API publique ESPN Scoreboard (sans clé API).

Utilisé en mode collecte directe pour régler automatiquement les paris suivis (paper trading)
et alimenter la courbe d'équité dans `web/data/performance.json`.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from ..models import parse_ts, utcnow

log = logging.getLogger(__name__)

BASE_URL = "https://site.api.espn.com/apis/site/v2/sports"
Transport = Callable[[str, float], tuple[int, bytes]]

# Correspondance préfixe sport_key -> endpoints ESPN publics couvrant les principales ligues
SPORT_ENDPOINTS: dict[str, list[str]] = {
    "soccer": [
        "soccer/fra.1",
        "soccer/fra.2",
        "soccer/eng.1",
        "soccer/eng.2",
        "soccer/esp.1",
        "soccer/ita.1",
        "soccer/ger.1",
        "soccer/ned.1",
        "soccer/por.1",
        "soccer/bel.1",
        "soccer/uefa.champions",
        "soccer/uefa.europa",
        "soccer/uefa.europa.conf",
    ],
    "basketball": [
        "basketball/nba",
        "basketball/mens-college-basketball",
    ],
    "icehockey": [
        "hockey/nhl",
    ],
    "americanfootball": [
        "football/nfl",
    ],
    "tennis": [
        "tennis/atp",
        "tennis/wta",
    ],
    "rugbyunion": [
        "rugby/270559",
    ],
}


@dataclass(frozen=True)
class FinishedScore:
    sport_prefix: str
    commence_time: datetime
    home: str
    away: str
    home_score: float
    away_score: float


def urllib_transport(url: str, timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": "valuebet-fr/1.0", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read() or b""


def parse_scoreboard(payload: dict, sport_prefix: str) -> list[FinishedScore]:
    """Extrait les scores terminés d'une réponse ESPN Scoreboard JSON."""
    out: list[FinishedScore] = []
    for ev in payload.get("events") or []:
        comps = ev.get("competitions") or []
        if not comps:
            continue
        comp = comps[0]
        status_type = (comp.get("status") or {}).get("type") or {}
        if not status_type.get("completed"):
            continue
        start = parse_ts(ev.get("date") or comp.get("date"))
        if start is None:
            continue
        competitors = comp.get("competitors") or []
        home_c = next((c for c in competitors if c.get("homeAway") == "home"), None)
        away_c = next((c for c in competitors if c.get("homeAway") == "away"), None)
        if not home_c or not away_c:
            continue
        home_name = ((home_c.get("team") or {}).get("displayName") or "").strip()
        away_name = ((away_c.get("team") or {}).get("displayName") or "").strip()
        if not home_name or not away_name:
            continue
        try:
            hs = float(home_c.get("score"))
            as_ = float(away_c.get("score"))
        except (TypeError, ValueError):
            continue
        out.append(FinishedScore(sport_prefix, start, home_name, away_name, hs, as_))
    return out


def fetch_scores_for_pending(
    tracked: dict[str, dict],
    now: datetime | None = None,
    timeout: float = 10.0,
    transport: Transport = urllib_transport,
    min_hours_after: float = 2.5,
    max_days: float = 4.0,
) -> tuple[list[FinishedScore], list[str]]:
    """Interroge uniquement les sports/dates où des paris suivis sont en attente de règlement."""
    now = now or utcnow()
    needed: dict[str, set[str]] = {}
    for rec in tracked.values():
        if rec.get("result") != "pending":
            continue
        start = parse_ts(rec.get("commence_time"))
        if start is None:
            continue
        age_h = (now - start).total_seconds() / 3600.0
        if not (min_hours_after <= age_h <= max_days * 24.0):
            continue
        prefix = str(rec.get("sport_key", "")).split("_", 1)[0]
        if prefix not in SPORT_ENDPOINTS:
            continue
        # Inclut la veille et le lendemain pour absorber les décalages horaires US/Europe
        d_utc = start.astimezone(timezone.utc).date()
        for delta in (-1, 0, 1):
            needed.setdefault(prefix, set()).add((d_utc + timedelta(days=delta)).strftime("%Y%m%d"))

    scores: list[FinishedScore] = []
    errors: list[str] = []
    seen: set[tuple[str, str, str, str]] = set()
    for prefix, dates in needed.items():
        date_span = sorted(dates)
        date_param = f"{date_span[0]}-{date_span[-1]}" if len(date_span) > 1 else date_span[0]
        for ep in SPORT_ENDPOINTS[prefix]:
            url = f"{BASE_URL}/{ep}/scoreboard?dates={date_param}"
            try:
                st, body = transport(url, timeout)
                if st != 200 or not body:
                    continue
                for sc in parse_scoreboard(json.loads(body), prefix):
                    k = (sc.sport_prefix, sc.home.lower(), sc.away.lower(), sc.commence_time.isoformat())
                    if k not in seen:
                        seen.add(k)
                        scores.append(sc)
            except Exception as exc:
                errors.append(f"espn {ep}: {exc}")

    if scores:
        log.info("ESPN scores : %d matchs terminés récupérés pour règlement", len(scores))
    return scores, errors
