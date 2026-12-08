"""Collecteur direct Unibet FR (pages SSR publiques).

Lit les matchs pré-match (`<psel-event-main>`) et leurs cotes déjà rendus côté serveur sur
unibet.fr via de simples requêtes HTTP GET polies. En cas de HTTP 403/429, s'arrête proprement
sans aucun contournement.
"""

from __future__ import annotations

import html as html_lib
import logging
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from ..models import BookMarket, Outcome, utcnow
from .matcher import RawBookEvent

log = logging.getLogger(__name__)

BASE_URL = "https://www.unibet.fr"
PARIS_TZ = ZoneInfo("Europe/Paris")
Transport = Callable[[str, float], tuple[int, bytes]]

DEFAULT_PAGES: list[tuple[str, str]] = [
    ("paris-football", "soccer"),
    ("paris-football/france/ligue-1-mcdonalds", "soccer"),
    ("paris-football/france/ligue-2-bkt", "soccer"),
    ("paris-football/angleterre/premier-league", "soccer"),
    ("paris-football/espagne/laliga", "soccer"),
    ("paris-football/italie/serie-a", "soccer"),
    ("paris-football/allemagne/bundesliga-1", "soccer"),
    ("paris-football/coupes-d-europe/ligue-des-champions", "soccer"),
    ("paris-football/coupes-d-europe/europa-league", "soccer"),
    ("paris-basketball", "basketball"),
    ("paris-basketball/usa/nba", "basketball"),
    ("paris-tennis", "tennis"),
    ("paris-rugby", "rugbyunion"),
    ("paris-rugby/france/top-14", "rugbyunion"),
    ("paris-hockey-sur-glace", "icehockey"),
    ("paris-handball", "handball"),
]

EVENT_MAIN_RE = re.compile(r"<psel-event-main\b.*?</psel-event-main>", re.S)
TEAM_RE = re.compile(r'class="psel-opponent__name"[^>]*>(.*?)</span>', re.S)
COMP_RE = re.compile(r'class="psel-event-info__competition"[^>]*>(.*?)</p>', re.S)
TIMER_RE = re.compile(r'class="psel-timer"[^>]*>(.*?)</time>', re.S)
BET_OPT_RE = re.compile(r'class="psel-bet-option"[^>]*>(.*?)</p>', re.S)
OUTCOME_RE = re.compile(
    r'class="psel-outcome__label"[^>]*>(.*?)</span>.*?class="psel-outcome__data"[^>]*>(.*?)</span>',
    re.S,
)
STRIP_TAGS_RE = re.compile(r"<[^>]+>")

TIME_TODAY_RE = re.compile(r"aujourd['’]?hui\s+à\s+(\d{1,2})h(\d{2})", re.I)
TIME_TOMORROW_RE = re.compile(r"demain\s+à\s+(\d{1,2})h(\d{2})", re.I)
TIME_DATE_RE = re.compile(r"le\s+(\d{1,2})/(\d{1,2})\s+à\s+(\d{1,2})h(\d{2})", re.I)
TIME_IN_MIN_RE = re.compile(r"dans\s+(\d{1,3})\s*min", re.I)
TIME_IN_HM_RE = re.compile(r"dans\s+(\d{1,2})h\s*(\d{0,2})", re.I)

REJECT_OPT_KEYWORDS = (
    "vainqueur",
    "handicap",
    "live",
    "combien",
    "plus / moins",
    "plus/moins",
    "double chance",
    "mi-temps",
    "quart-temps",
    "période",
    "buteur",
)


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


def _clean(raw: str) -> str:
    txt = STRIP_TAGS_RE.sub("", raw)
    return re.sub(r"\s+", " ", html_lib.unescape(txt)).strip()


def parse_french_timer(label: str, now: datetime) -> datetime | None:
    """Convertit un horaire Unibet FR (heure de Paris) en datetime UTC."""
    txt = label.strip()
    if not txt:
        return None
    now_paris = now.astimezone(PARIS_TZ)

    m = TIME_TODAY_RE.search(txt)
    if m:
        dt = now_paris.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
        return dt.astimezone(timezone.utc)

    m = TIME_TOMORROW_RE.search(txt)
    if m:
        day = now_paris + timedelta(days=1)
        dt = day.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
        return dt.astimezone(timezone.utc)

    m = TIME_DATE_RE.search(txt)
    if m:
        d, mo, hh, mm = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
        year = now_paris.year
        try:
            dt = datetime(year, mo, d, hh, mm, tzinfo=PARIS_TZ)
        except ValueError:
            return None
        # Passage d'année (ex. match en janvier affiché en décembre)
        if dt < now_paris - timedelta(days=30):
            try:
                dt = datetime(year + 1, mo, d, hh, mm, tzinfo=PARIS_TZ)
            except ValueError:
                return None
        return dt.astimezone(timezone.utc)

    m = TIME_IN_MIN_RE.search(txt)
    if m:
        return (now + timedelta(minutes=int(m.group(1)))).replace(second=0, microsecond=0)

    m = TIME_IN_HM_RE.search(txt)
    if m:
        hrs = int(m.group(1))
        mins = int(m.group(2)) if m.group(2) else 0
        return (now + timedelta(hours=hrs, minutes=mins)).replace(second=0, microsecond=0)

    return None


def parse_html(html: str, sport_group: str, now: datetime | None = None) -> list[RawBookEvent]:
    """Extrait les événements pré-match (`<psel-event-main>`) depuis le SSR Unibet FR."""
    now = now or utcnow()
    seen: set[tuple[str, str, str]] = set()
    out: list[RawBookEvent] = []

    for blk in EVENT_MAIN_RE.findall(html):
        teams = [_clean(t) for t in TEAM_RE.findall(blk)]
        if len(teams) != 2 or not teams[0] or not teams[1]:
            continue
        home, away = teams[0], teams[1]

        opt_m = BET_OPT_RE.search(blk)
        if opt_m:
            opt_txt = _clean(opt_m.group(1)).lower()
            if any(k in opt_txt for k in REJECT_OPT_KEYWORDS):
                continue

        tm_m = TIMER_RE.search(blk)
        if not tm_m:
            continue
        start = parse_french_timer(_clean(tm_m.group(1)), now)
        if start is None or start <= now:
            continue

        raw_outs = [(_clean(lbl), _clean(val)) for lbl, val in OUTCOME_RE.findall(blk)]
        if len(raw_outs) not in (2, 3):
            continue
        if sport_group == "soccer" and len(raw_outs) != 3:
            continue

        ocs: list[Outcome] = []
        for idx, (lbl, val_str) in enumerate(raw_outs):
            try:
                price = float(val_str.replace(",", "."))
            except ValueError:
                continue
            if price <= 1.0:
                continue
            if len(raw_outs) == 3:
                if idx == 0:
                    ocs.append(Outcome(home, price))
                elif idx == 1 and lbl.lower() in ("n", "nul", "match nul", "x"):
                    ocs.append(Outcome("Draw", price))
                elif idx == 2:
                    ocs.append(Outcome(away, price))
            else:
                ocs.append(Outcome(home if idx == 0 else away, price))

        if len(ocs) != len(raw_outs):
            continue

        comp_m = COMP_RE.search(blk)
        comp = _clean(comp_m.group(1)) if comp_m else ""
        key = (home.lower(), away.lower(), start.isoformat())
        if key in seen:
            continue
        seen.add(key)

        out.append(
            RawBookEvent(
                sport_group=sport_group,
                league=comp,
                commence_time=start,
                home=home,
                away=away,
                book_key="unibet_fr",
                book_title="Unibet",
                markets={"h2h": BookMarket("h2h", ocs, now)},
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
    """Collecte les pages publiques Unibet FR ; s'arrête proprement sur HTTP 403/429."""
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
                errors.append(f"unibet_fr: accès bloqué (HTTP {st}), arrêt propre")
                break
            if st != 200:
                continue
            for ev in parse_html(body.decode("utf-8", "replace"), sport, now=now):
                key = (ev.home.lower(), ev.away.lower(), ev.commence_time.isoformat())
                if key not in seen:
                    seen.add(key)
                    out.append(ev)
        except Exception as exc:
            errors.append(f"unibet_fr ({slug}): {exc}")

    log.info("Unibet FR : %d événements pré-match extraits", len(out))
    return out, errors
