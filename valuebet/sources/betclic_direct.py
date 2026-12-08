"""Collecteur direct Betclic FR (pages SSR publiques, état JSON `ng-state`).

Effectue de simples requêtes HTTP GET polies sur les pages sport/compétition publiques de betclic.fr
et lit le bloc JSON structuré `<script id="ng-state">` déjà renvoyé par le serveur. Si un blocage
(403/429/CAPTCHA) survient, la collecte s'arrête proprement sans aucun contournement.
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime

from ..models import BookMarket, Outcome, parse_ts, utcnow
from .matcher import RawBookEvent

log = logging.getLogger(__name__)

BASE_URL = "https://www.betclic.fr"
Transport = Callable[[str, float], tuple[int, bytes]]

NG_STATE_RE = re.compile(r'<script id="ng-state" type="application/json">(.*?)</script>', re.S)

# Pages publiques principales (compétitions majeures + pages sport générales)
DEFAULT_PAGES: list[tuple[str, str]] = [
    ("football-sfootball/ligue-des-champions-c8", "soccer"),
    ("football-sfootball/ligue-europa-c3453", "soccer"),
    ("football-sfootball/ligue-conference-c28946", "soccer"),
    ("football-sfootball/ligue-1-mcdonald-s-c4", "soccer"),
    ("football-sfootball/ligue-2-bkt-c19", "soccer"),
    ("football-sfootball/angl-premier-league-c3", "soccer"),
    ("football-sfootball/angl-championship-c28", "soccer"),
    ("football-sfootball/esp-liga-primera-c7", "soccer"),
    ("football-sfootball/italie-serie-a-c6", "soccer"),
    ("football-sfootball/all-bundesliga-c5", "soccer"),
    ("football-sfootball/portugal-liga-portugal-c32", "soccer"),
    ("football-sfootball/pays-bas-eredivisie-c21", "soccer"),
    ("football-s1", "soccer"),
    ("basket-ball-sbasketball/nba-c13", "basketball"),
    ("basket-ball-sbasketball/euroligue-c14", "basketball"),
    ("basket-ball-sbasketball/betclic-elite-c15", "basketball"),
    ("basket-ball-s4", "basketball"),
    ("tennis-stennis", "tennis"),
    ("hockey-sur-glace-s13", "icehockey"),
    ("handball-shandball", "handball"),
    ("rugby-a-xv-srugby/top-14-c26", "rugbyunion"),
    ("football-americain-samerican_football/nfl-c84", "americanfootball"),
]

SPORT_CODE_MAP = {
    "football": "soccer",
    "basketball": "basketball",
    "tennis": "tennis",
    "ice_hockey": "icehockey",
    "hockey": "icehockey",
    "handball": "handball",
    "rugby_union": "rugbyunion",
    "rugby": "rugbyunion",
    "american_football": "americanfootball",
}


def urllib_transport(url: str, timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "valuebet-fr/1.0", "Accept": "text/html,application/xhtml+xml"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read() or b""


def parse_html(html: str, default_sport: str, now: datetime | None = None) -> list[RawBookEvent]:
    """Extrait les matchs pré-match et leurs cotes principales depuis le JSON `ng-state` de Betclic."""
    now = now or utcnow()
    m = NG_STATE_RE.search(html)
    if not m:
        return []
    try:
        ng = json.loads(m.group(1))
    except json.JSONDecodeError:
        return []

    seen_ids: set[str] = set()
    out: list[RawBookEvent] = []
    for val in ng.values():
        if not isinstance(val, dict):
            continue
        resp = val.get("response")
        if not isinstance(resp, dict):
            continue
        payload = resp.get("payload")
        if not isinstance(payload, dict) or not isinstance(payload.get("matches"), list):
            continue
        for match in payload["matches"]:
            mid = str(match.get("matchId") or "")
            if not mid or mid in seen_ids or match.get("isLive"):
                continue
            seen_ids.add(mid)
            contestants = match.get("contestants") or []
            if len(contestants) < 2:
                continue
            home = str(contestants[0].get("name") or "").strip()
            away = str(contestants[1].get("name") or "").strip()
            start = parse_ts(match.get("matchDateUtc"))
            if not home or not away or start is None:
                continue

            mkt = match.get("market") or {}
            sels = mkt.get("mainSelections") or []
            if len(sels) not in (2, 3):
                continue

            # Vérifie que c'est bien le marché résultat principal (pas un handicap/buteur)
            mkt_name = str(mkt.get("name") or "").lower()
            if any(bad in mkt_name for bad in ("handicap", "plus/moins", "buteur", "double chance", "mi-temps")):
                continue

            ocs: list[Outcome] = []
            for idx, sel in enumerate(sels):
                odds = sel.get("odds")
                if not isinstance(odds, (int, float)) or odds <= 1.0 or sel.get("status") not in (1, None):
                    continue
                sname = str(sel.get("name") or "").strip()
                if len(sels) == 3:
                    if idx == 0:
                        ocs.append(Outcome(home, float(odds)))
                    elif idx == 1 or sname.lower() in ("nul", "match nul", "x", "draw"):
                        ocs.append(Outcome("Draw", float(odds)))
                    else:
                        ocs.append(Outcome(away, float(odds)))
                else:
                    ocs.append(Outcome(home if idx == 0 else away, float(odds)))

            if len(ocs) != len(sels):
                continue
            comp = match.get("competition") or {}
            sport_code = str(((comp.get("sport") or {}).get("code") or "")).lower()
            sg = SPORT_CODE_MAP.get(sport_code, default_sport)
            out.append(
                RawBookEvent(
                    sport_group=sg,
                    league=str(comp.get("name") or ""),
                    commence_time=start,
                    home=home,
                    away=away,
                    book_key="betclic_fr",
                    book_title="Betclic",
                    markets={"h2h": BookMarket("h2h", ocs, now)},
                    last_update=now,
                )
            )
    return out


def fetch(
    pages: list[tuple[str, str]] | None = None,
    timeout: float = 15.0,
    delay_s: float = 0.25,
    transport: Transport = urllib_transport,
    sleep: Callable[[float], None] = time.sleep,
    now: datetime | None = None,
) -> tuple[list[RawBookEvent], list[str]]:
    """Collecte les pages publiques Betclic FR avec politesse ; s'arrête immédiatement si HTTP 403/429."""
    now = now or utcnow()
    seen: set[tuple[str, str, str]] = set()
    out: list[RawBookEvent] = []
    errors: list[str] = []

    for idx, (slug, sport) in enumerate(pages or DEFAULT_PAGES):
        if idx > 0 and delay_s > 0:
            sleep(delay_s)
        try:
            st, body = transport(f"{BASE_URL}/{slug}", timeout)
            if st in (403, 429):
                errors.append(f"betclic_fr: accès bloqué (HTTP {st}), arrêt propre")
                break
            if st != 200:
                continue
            for ev in parse_html(body.decode("utf-8", "replace"), sport, now=now):
                key = (ev.home.lower(), ev.away.lower(), ev.commence_time.isoformat())
                if key not in seen:
                    seen.add(key)
                    out.append(ev)
        except Exception as exc:
            errors.append(f"betclic_fr ({slug}): {exc}")

    log.info("Betclic FR : %d événements pré-match extraits", len(out))
    return out, errors
