"""Collecteur direct Pinnacle (API Guest Arcadia — publique, sans clé, sans quota).

Points d'accès publics utilisés :
  - GET https://guest.api.arcadia.pinnacle.com/0.1/sports/{id}/matchups?withSpecials=false
  - GET https://guest.api.arcadia.pinnacle.com/0.1/sports/{id}/markets/straight

Récupère les cotes sharp (moneyline 2/3 issues, totals, spreads) en 2 requêtes par sport.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime, timezone

from ..models import BookMarket, BookOdds, Event, Outcome, parse_ts, utcnow

log = logging.getLogger(__name__)

BASE_URL = "https://guest.api.arcadia.pinnacle.com/0.1"
Transport = Callable[[str, float], tuple[int, bytes]]

# IDs de sports Pinnacle Arcadia -> préfixe sport_key canonique
SPORTS: list[tuple[int, str, str]] = [
    (29, "soccer", "Football"),
    (4, "basketball", "Basketball"),
    (33, "tennis", "Tennis"),
    (19, "icehockey", "Hockey"),
    (18, "handball", "Handball"),
    (27, "rugbyunion", "Rugby"),
    (15, "americanfootball", "Football US"),
    (22, "mma", "MMA"),
    (6, "boxing", "Boxe"),
]

# Ligues « dérivées » Pinnacle (corners, cartons, tirs…) à exclure pour ne jamais polluer les matchs principaux
EXCLUDE_LEAGUE_RE = re.compile(
    r"\b(corners|bookings|cards|shots|fouls|offsides|throw|fantasy|simulated|esoccer|ebasketball|cyber)\b",
    re.IGNORECASE,
)


def american_to_decimal(price: int | float) -> float | None:
    """Convertit une cote américaine Pinnacle (-113, +206) en cote décimale exacte."""
    if not isinstance(price, (int, float)) or price == 0:
        return None
    if price > 0:
        return round(1.0 + price / 100.0, 4)
    return round(1.0 + 100.0 / abs(price), 4)


def urllib_transport(url: str, timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "valuebet-fr/1.0", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read() or b""


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return s[:40] or "other"


def parse_sport(
    sport_prefix: str,
    matchups: list[dict],
    markets: list[dict],
    now: datetime | None = None,
) -> list[Event]:
    """Assemble les événements `Event` (avec book `pinnacle`) pour un sport Pinnacle."""
    now = now or utcnow()
    by_id: dict[int, Event] = {}
    for m in matchups:
        if m.get("type") != "matchup" or m.get("isLive") or m.get("parentId") is not None:
            continue
        league = (m.get("league") or {}).get("name") or ""
        if EXCLUDE_LEAGUE_RE.search(league):
            continue
        parts = m.get("participants") or []
        home = next((p.get("name") for p in parts if p.get("alignment") == "home"), None)
        away = next((p.get("name") for p in parts if p.get("alignment") == "away"), None)
        start = parse_ts(m.get("startTime"))
        if not home or not away or start is None:
            continue
        mid = m.get("id")
        if not isinstance(mid, int):
            continue
        sport_key = f"{sport_prefix}_{_slug(league)}"
        by_id[mid] = Event(
            id=f"pin_{mid}",
            sport_key=sport_key,
            sport_title=league or sport_prefix.capitalize(),
            commence_time=start,
            home=str(home).strip(),
            away=str(away).strip(),
        )

    # Indexe les marchés période 0 (match entier) ouverts, en gardant la limite la plus élevée par ligne
    grouped: dict[tuple[int, str, str], tuple[float, list[Outcome]]] = {}
    for mk in markets:
        if mk.get("period") != 0 or mk.get("status") != "open":
            continue
        mid = mk.get("matchupId")
        ev = by_id.get(mid)
        if ev is None:
            continue
        mtype = mk.get("type")
        prices = mk.get("prices") or []
        limit = max((float(x.get("amount", 0)) for x in (mk.get("limits") or [])), default=0.0)
        # Priorise toujours la ligne principale (isAlternate=False)
        priority = limit + (0.0 if mk.get("isAlternate") else 1e9)

        if mtype == "moneyline":
            ocs: list[Outcome] = []
            for p in prices:
                dec = american_to_decimal(p.get("price"))
                if dec is None or dec <= 1.0:
                    continue
                des = p.get("designation")
                if des == "home":
                    ocs.append(Outcome(ev.home, dec))
                elif des == "away":
                    ocs.append(Outcome(ev.away, dec))
                elif des == "draw":
                    ocs.append(Outcome("Draw", dec))
            if len(ocs) >= 2:
                k = (mid, "h2h", "")
                if k not in grouped or priority > grouped[k][0]:
                    grouped[k] = (priority, ocs)

        elif mtype == "total":
            ocs = []
            pts = None
            for p in prices:
                dec = american_to_decimal(p.get("price"))
                pt = p.get("points")
                if dec is None or dec <= 1.0 or pt is None:
                    continue
                pts = float(pt)
                des = p.get("designation")
                if des == "over":
                    ocs.append(Outcome("Over", dec, pts))
                elif des == "under":
                    ocs.append(Outcome("Under", dec, pts))
            if len(ocs) == 2 and pts is not None:
                k = (mid, "totals", f"{pts:g}")
                if k not in grouped or priority > grouped[k][0]:
                    grouped[k] = (priority, ocs)

        elif mtype == "spread":
            ocs = []
            home_pt = None
            for p in prices:
                dec = american_to_decimal(p.get("price"))
                pt = p.get("points")
                if dec is None or dec <= 1.0 or pt is None:
                    continue
                des = p.get("designation")
                if des == "home":
                    home_pt = float(pt)
                    ocs.append(Outcome(ev.home, dec, float(pt)))
                elif des == "away":
                    ocs.append(Outcome(ev.away, dec, float(pt)))
            if len(ocs) == 2 and home_pt is not None:
                k = (mid, "spreads", f"{home_pt:g}")
                if k not in grouped or priority > grouped[k][0]:
                    grouped[k] = (priority, ocs)

    for (mid, mkey, _), (_, ocs) in grouped.items():
        ev = by_id[mid]
        book = ev.books.setdefault("pinnacle", BookOdds("pinnacle", "Pinnacle", now))
        if mkey in book.markets:
            book.markets[mkey].outcomes.extend(ocs)
        else:
            book.markets[mkey] = BookMarket(mkey, list(ocs), now)

    return [ev for ev in by_id.values() if "pinnacle" in ev.books]


def fetch_all(
    sports: list[tuple[int, str, str]] | None = None,
    timeout: float = 15.0,
    transport: Transport = urllib_transport,
    now: datetime | None = None,
) -> tuple[list[Event], list[str]]:
    """Collecte tous les sports Pinnacle actifs demandés. Renvoie (events, erreurs)."""
    now = now or utcnow()
    target_sports = list(sports or SPORTS)

    # Vérifie quels sports ont au moins 1 match ouvert (évite les HTTP 401 sur sports hors-saison comme Rugby)
    if sports is None:
        try:
            st_sp, b_sp = transport(f"{BASE_URL}/sports", min(timeout, 10.0))
            if st_sp == 200 and b_sp:
                active_ids = {int(s["id"]) for s in json.loads(b_sp) if s.get("matchupCount", 0) > 0}
                if active_ids:
                    target_sports = [row for row in target_sports if row[0] in active_ids]
        except Exception:
            pass

    out: list[Event] = []
    errors: list[str] = []
    for sid, prefix, label in target_sports:
        try:
            st1, b1 = transport(f"{BASE_URL}/sports/{sid}/matchups?withSpecials=false", timeout)
            st2, b2 = transport(f"{BASE_URL}/sports/{sid}/markets/straight", timeout)
            if st1 != 200 or st2 != 200:
                errors.append(f"pinnacle {label}: HTTP {st1}/{st2}")
                continue
            evs = parse_sport(prefix, json.loads(b1), json.loads(b2), now=now)
            out.extend(evs)
            log.info("Pinnacle %-11s : %d matchs pré-match", label, len(evs))
        except Exception as exc:
            errors.append(f"pinnacle {label}: {exc}")
    return out, errors
