"""Collecteur direct NetBet FR (pages SSR publiques).

Lit les objets d'événements et de cotes (1N2 / Face à Face, Plus/Moins, Handicap 2 choix) déjà
présents dans le rendu serveur public de netbet.fr via de simples requêtes HTTP GET polies.
En cas de HTTP 403/429, s'arrête proprement sans aucun contournement.
"""

from __future__ import annotations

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

BASE_URL = "https://www.netbet.fr"
Transport = Callable[[str, float], tuple[int, bytes]]

DEFAULT_PAGES: list[tuple[str, str]] = [
    ("football", "soccer"),
    ("football/france/ligue-1-mcdonald-s-r", "soccer"),
    ("football/france/ligue-2-bkt-r", "soccer"),
    ("football/angleterre/premier-league", "soccer"),
    ("football/angleterre/championship", "soccer"),
    ("football/espagne/laliga", "soccer"),
    ("football/italie/serie-a", "soccer"),
    ("football/allemagne/bundesliga", "soccer"),
    ("football/pays-bas/eredivisie", "soccer"),
    ("football/portugal/primeira-liga", "soccer"),
    ("football/belgique/jupiler-league", "soccer"),
    ("football/ligue-des-champions/ligue-des-champions", "soccer"),
    ("football/ligue-europa/ligue-europa", "soccer"),
    ("football/ligue-conference/ligue-conference", "soccer"),
    ("basketball", "basketball"),
    ("basketball/etats-unis/nba", "basketball"),
    ("basketball/coupes-d-europe/euroligue", "basketball"),
    ("basketball/coupes-d-europe/eurocoupe", "basketball"),
    ("basketball/espagne/liga-endesa", "basketball"),
    ("hockey-glace", "icehockey"),
    ("hockey-glace/etats-unis/nhl", "icehockey"),
    ("handball", "handball"),
    ("tennis", "tennis"),
    ("rugby", "rugbyunion"),
    ("rugby/france/top-14", "rugbyunion"),
    ("foot-us/etats-unis/nfl", "americanfootball"),
]

# Repère l'en-tête de chaque événement ("A \u002F B" + date ISO start:"...")
EVENT_HEAD_RE = re.compile(
    r'"([^"\\]{2,80})\\u002F([^"\\]{2,80})".{0,280}?start:"(\d{4}-\d{2}-\d{2}T[^"]+)"',
    re.S,
)
# Extrait chaque marché {question:{label:"..."},choices:[...]} dans le bloc de l'événement
MARKET_BLOCK_RE = re.compile(
    r'question:\{label:"([^"]+)"[^}]*\},choices:\[(.*?)\]',
    re.S,
)
# Nuxt minifie parfois `odd:j` quand une cote vaut exactement 2.00 ; `oddsDisplay:"2.00"` est toujours littéral.
CHOICE_DISPLAY_RE = re.compile(
    r'actor:\{[^}]*label:"([^"]+)"[^}]*\},oddsDisplay:"([0-9]+(?:\.[0-9]+)?)"',
    re.S,
)
CHOICE_FALLBACK_RE = re.compile(r'odd:([0-9]+(?:\.[0-9]+)?),.*?actor:\{[^}]*label:"([^"]+)"', re.S)
TOTAL_CHOICE_RE = re.compile(r"^(Plus|Moins)\s+de\s+([0-9]+(?:[.,][0-9]+)?)$", re.I)
HANDICAP_CHOICE_RE = re.compile(r"^\(\s*([+-]?[0-9]+(?:[.,][0-9]+)?)\s*\)\s*(.+)$")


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


def _unescape_js(s: str) -> str:
    return (
        s.replace(r"\u002F", "/")
        .replace(r"\u0026", "&")
        .replace(r"\u0027", "'")
        .replace(r"\"", '"')
        .strip()
    )


def _extract_choices(choices_blob: str) -> list[tuple[str, str]]:
    """Extrait les couples (odd_str, actor_label) en privilégiant `oddsDisplay` (toujours littéral)."""
    disp = CHOICE_DISPLAY_RE.findall(choices_blob)
    if disp:
        return [(odd_str, lbl) for lbl, odd_str in disp]
    return CHOICE_FALLBACK_RE.findall(choices_blob)


def _match_side(label: str, home: str, away: str, idx: int) -> str:
    low = label.lower()
    if low == home.lower() or home.lower() in low or low in home.lower():
        return home
    if low == away.lower() or away.lower() in low or low in away.lower():
        return away
    return home if idx == 0 else away


def _parse_event_markets(chunk: str, home: str, away: str, sport_group: str, now: datetime) -> dict[str, BookMarket]:
    """Parse tous les marchés pertinents (h2h, totals, spreads) dans le bloc JS d'un événement."""
    h2h_ocs: list[Outcome] = []
    totals_map: dict[tuple[str, float], Outcome] = {}
    spreads_map: dict[tuple[str, float], Outcome] = {}

    for m in MARKET_BLOCK_RE.finditer(chunk):
        q = _unescape_js(m.group(1)).lower()
        raw_choices = _extract_choices(m.group(2))
        if len(raw_choices) not in (2, 3):
            continue

        # Exclut les marchés dérivés / promotions / mi-temps
        if any(bad in q for bad in ("mi-temps", "quart", "période", "garantie", "double chance", "les 2 équipes", "buteur")):
            continue

        # 1. Marchés Totals (Plus/Moins match entier)
        if ("plus ou moins de buts" in q or "plus ou moins de points" in q) and len(raw_choices) == 2:
            # En hockey/basket, préfère prolongations incluses (= format Pinnacle) ; en foot, temps rég.
            if sport_group in ("basketball", "icehockey") and "temps réglementaire" in q:
                continue
            pair: list[Outcome] = []
            for odd_str, lbl in raw_choices:
                try:
                    price = float(odd_str)
                except ValueError:
                    continue
                if price <= 1.0:
                    continue
                tm = TOTAL_CHOICE_RE.match(_unescape_js(lbl))
                if not tm:
                    continue
                side = "Over" if tm.group(1).lower() == "plus" else "Under"
                val = float(tm.group(2).replace(",", "."))
                pair.append(Outcome(side, price, val))
            if len(pair) == 2 and pair[0].point == pair[1].point and pair[0].name != pair[1].name:
                for o in pair:
                    totals_map[(o.name, o.point or 0.0)] = o
            continue

        # 2. Marchés Spreads (Handicap 2 choix)
        if "handicap" in q and len(raw_choices) == 2:
            if sport_group in ("basketball", "icehockey") and "temps réglementaire" in q:
                continue
            pair = []
            for idx, (odd_str, lbl) in enumerate(raw_choices):
                try:
                    price = float(odd_str)
                except ValueError:
                    continue
                if price <= 1.0:
                    continue
                hm = HANDICAP_CHOICE_RE.match(_unescape_js(lbl))
                if not hm:
                    continue
                pt = float(hm.group(1).replace(",", "."))
                team_lbl = hm.group(2).strip()
                side = _match_side(team_lbl, home, away, idx)
                pair.append(Outcome(side, price, pt))
            if len(pair) == 2 and pair[0].name != pair[1].name and abs((pair[0].point or 0) + (pair[1].point or 0)) < 1e-6:
                for o in pair:
                    spreads_map[(o.name, o.point or 0.0)] = o
            continue

        # 3. Marché principal h2h (1N2 ou Face à Face 2 issues)
        if any(k in q for k in ("qui va gagner", "vainqueur", "résultat")):
            # En hockey/basketball, privilégie prolongations incluses (2 issues = Pinnacle moneyline)
            if sport_group == "icehockey" and "temps réglementaire" in q and h2h_ocs:
                continue
            if sport_group == "soccer" and len(raw_choices) != 3:
                continue
            # Garde-fou : un marché à 2 issues ne doit JAMAIS contenir « Nul » (signe d'un 1N2 tronqué)
            if len(raw_choices) == 2 and any(_unescape_js(lbl).lower() in ("nul", "match nul", "x") for _, lbl in raw_choices):
                continue
            # Ne remplace pas un h2h 2-way OT-inclus déjà trouvé en NHL/NBA par un 3-way temps rég.
            if h2h_ocs and not (sport_group in ("icehockey", "basketball") and len(h2h_ocs) == 3 and len(raw_choices) == 2):
                continue

            ocs: list[Outcome] = []
            for idx, (odd_str, lbl) in enumerate(raw_choices):
                try:
                    price = float(odd_str)
                except ValueError:
                    continue
                if price <= 1.0:
                    continue
                lbl_clean = _unescape_js(lbl)
                if len(raw_choices) == 3:
                    if idx == 0:
                        ocs.append(Outcome(home, price))
                    elif idx == 1 or lbl_clean.lower() in ("nul", "match nul", "x"):
                        ocs.append(Outcome("Draw", price))
                    else:
                        ocs.append(Outcome(away, price))
                else:
                    ocs.append(Outcome(home if idx == 0 else away, price))
            if len(ocs) == len(raw_choices):
                h2h_ocs = ocs

    mkts: dict[str, BookMarket] = {}
    if len(h2h_ocs) >= 2:
        mkts["h2h"] = BookMarket("h2h", h2h_ocs, now)
    if len(totals_map) >= 2:
        mkts["totals"] = BookMarket("totals", list(totals_map.values()), now)
    if len(spreads_map) >= 2:
        mkts["spreads"] = BookMarket("spreads", list(spreads_map.values()), now)
    return mkts


def parse_html(html: str, sport_group: str, now: datetime | None = None) -> list[RawBookEvent]:
    """Extrait les matchs pré-match et leurs marchés (h2h, totals, spreads) depuis le SSR NetBet FR."""
    now = now or utcnow()
    seen: set[tuple[str, str, str]] = set()
    out: list[RawBookEvent] = []
    heads = list(EVENT_HEAD_RE.finditer(html))

    for i, m in enumerate(heads):
        home = _unescape_js(m.group(1))
        away = _unescape_js(m.group(2))
        start = parse_ts(m.group(3))
        if not home or not away or start is None or start <= now:
            continue

        chunk_start = m.end()
        next_start = heads[i + 1].start() if i + 1 < len(heads) else len(html)
        chunk = html[chunk_start : min(next_start, chunk_start + 18000)]

        mkts = _parse_event_markets(chunk, home, away, sport_group, now)
        if not mkts:
            continue

        key = (home.lower(), away.lower(), start.isoformat())
        if key in seen:
            continue
        seen.add(key)
        out.append(
            RawBookEvent(
                sport_group=sport_group,
                league="",
                commence_time=start,
                home=home,
                away=away,
                book_key="netbet_fr",
                book_title="NetBet",
                markets=mkts,
                last_update=now,
            )
        )
    return out


def fetch(
    pages: list[tuple[str, str]] | None = None,
    timeout: float = 15.0,
    delay_s: float = 0.20,
    transport: Transport = urllib_transport,
    sleep: Callable[[float], None] = time.sleep,
    now: datetime | None = None,
) -> tuple[list[RawBookEvent], list[str]]:
    """Collecte les pages publiques NetBet FR ; s'arrête proprement sur HTTP 403/429."""
    now = now or utcnow()
    by_key: dict[tuple[str, str, str], RawBookEvent] = {}
    errors: list[str] = []

    for idx, (slug, sport) in enumerate(pages or DEFAULT_PAGES):
        if idx > 0 and delay_s > 0:
            sleep(delay_s)
        try:
            st, body = transport(f"{BASE_URL}/{slug}", timeout)
            if st in (403, 429):
                errors.append(f"netbet_fr: accès bloqué (HTTP {st}), arrêt propre")
                break
            if st != 200:
                continue
            for ev in parse_html(body.decode("utf-8", "replace"), sport, now=now):
                key = (ev.home.lower(), ev.away.lower(), ev.commence_time.isoformat())
                if key not in by_key:
                    by_key[key] = ev
                else:
                    # Enrichit un événement déjà trouvé sur la page générale avec les totals/spreads de la page ligue
                    prev = by_key[key]
                    for mkey, bm in ev.markets.items():
                        if mkey not in prev.markets or len(bm.outcomes) > len(prev.markets[mkey].outcomes):
                            prev.markets[mkey] = bm
        except Exception as exc:
            errors.append(f"netbet_fr ({slug}): {exc}")

    out = list(by_key.values())
    log.info("NetBet FR : %d événements pré-match extraits", len(out))
    return out, errors
