"""Collecteur direct NetBet FR (pages SSR publiques).

Lit les objets d'événements et de cotes déjà présents dans le rendu serveur public de netbet.fr
via de simples requêtes HTTP GET polies. En cas de HTTP 403/429, s'arrête proprement sans aucun
contournement.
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
    ("football/ligue-des-champions/ligue-des-champions", "soccer"),
    ("football/ligue-europa/ligue-europa", "soccer"),
    ("football/ligue-conference/ligue-conference", "soccer"),
    ("basketball", "basketball"),
    ("basketball/etats-unis/nba", "basketball"),
    ("tennis", "tennis"),
    ("rugby", "rugbyunion"),
]

# Extrait les blocs événement contenant titre ("A / B"), date ISO, et question principale + choix/cotes
EVENT_BLOCK_RE = re.compile(
    r'"([^"\\]{2,80})\\u002F([^"\\]{2,80})"'
    r'.{0,260}?start:"(\d{4}-\d{2}-\d{2}T[^"]+)"'
    r'.{0,520}?choices:\{question:\{label:"([^"]+)"[^}]*\},choices:\[(.*?)\]',
    re.S,
)
CHOICE_RE = re.compile(r'odd:([0-9]+(?:\.[0-9]+)?),.*?actor:\{[^}]*label:"([^"]+)"', re.S)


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


def parse_html(html: str, sport_group: str, now: datetime | None = None) -> list[RawBookEvent]:
    """Extrait les matchs pré-match et leurs cotes principales depuis le rendu SSR NetBet FR."""
    now = now or utcnow()
    seen: set[tuple[str, str, str]] = set()
    out: list[RawBookEvent] = []

    for m in EVENT_BLOCK_RE.finditer(html):
        home = _unescape_js(m.group(1))
        away = _unescape_js(m.group(2))
        start = parse_ts(m.group(3))
        question = _unescape_js(m.group(4)).lower()
        choices_blob = m.group(5)

        if not home or not away or start is None or start <= now:
            continue
        if not any(k in question for k in ("qui va gagner", "vainqueur", "résultat")):
            continue

        raw_choices = CHOICE_RE.findall(choices_blob)
        if len(raw_choices) not in (2, 3):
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

        if len(ocs) != len(raw_choices):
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
    """Collecte les pages publiques NetBet FR ; s'arrête proprement sur HTTP 403/429."""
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
                errors.append(f"netbet_fr: accès bloqué (HTTP {st}), arrêt propre")
                break
            if st != 200:
                continue
            for ev in parse_html(body.decode("utf-8", "replace"), sport, now=now):
                key = (ev.home.lower(), ev.away.lower(), ev.commence_time.isoformat())
                if key not in seen:
                    seen.add(key)
                    out.append(ev)
        except Exception as exc:
            errors.append(f"netbet_fr ({slug}): {exc}")

    log.info("NetBet FR : %d événements pré-match extraits", len(out))
    return out, errors
