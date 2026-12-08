"""Client The Odds API v4 (https://the-odds-api.com/liveapi/guides/v4/).

- `/sports` et `/sports/{sport}/events` sont gratuits (ne consomment pas de crédits).
- `/sports/{sport}/odds` coûte `nb_marchés × nb_régions` crédits ; avec le paramètre `bookmakers`,
  chaque tranche de 10 bookmakers compte comme une région.
- `/sports/{sport}/scores` coûte 1 crédit (2 avec `daysFrom`).

Implémenté en stdlib (urllib) pour zéro dépendance ; le transport est injectable pour les tests.
"""

from __future__ import annotations

import json
import logging
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..models import BookMarket, BookOdds, Event, Outcome, parse_ts

log = logging.getLogger(__name__)

Transport = Callable[[str, float], tuple[int, dict[str, str], bytes]]


class OddsApiError(RuntimeError):
    pass


class AuthError(OddsApiError):
    pass


class QuotaExceeded(OddsApiError):
    pass


def urllib_transport(url: str, timeout: float) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": "valuebet-fr/1.0", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (URL contrôlée)
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, e.read() or b""


@dataclass
class Quota:
    remaining: int | None = None
    used: int | None = None
    last_cost: int | None = None


def estimate_cost(n_markets: int, n_bookmakers: int) -> int:
    return max(1, n_markets) * max(1, math.ceil(n_bookmakers / 10))


class TheOddsApi:
    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.the-odds-api.com",
        timeout: float = 20.0,
        transport: Transport | None = None,
        max_retries: int = 3,
        backoff_s: float = 1.5,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key:
            raise AuthError("clé API manquante : définissez ODDS_API_KEY (gratuite sur the-odds-api.com)")
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.transport = transport or urllib_transport
        self.max_retries = max_retries
        self.backoff_s = backoff_s
        self.sleep = sleep
        self.quota = Quota()
        self.credits_spent = 0

    # -- HTTP -------------------------------------------------------------------------------
    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        q = {"apiKey": self.api_key, **{k: v for k, v in (params or {}).items() if v not in (None, "")}}
        url = f"{self.base_url}{path}?{urllib.parse.urlencode(q)}"
        safe_url = url.replace(self.api_key, "***")
        last_err: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                status, headers, body = self.transport(url, self.timeout)
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                last_err = OddsApiError(f"réseau: {e}")
                log.warning("Erreur réseau sur %s (essai %d): %s", safe_url, attempt + 1, e)
            else:
                self._update_quota(headers)
                if status == 200:
                    try:
                        return json.loads(body.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError) as e:
                        raise OddsApiError(f"réponse JSON invalide: {e}") from e
                msg = body.decode("utf-8", "replace")[:300]
                if status == 401:
                    if "quota" in msg.lower() or "usage" in msg.lower():
                        raise QuotaExceeded(f"quota épuisé: {msg}")
                    raise AuthError(f"clé API refusée: {msg}")
                if status == 422:
                    raise OddsApiError(f"paramètres invalides ({safe_url}): {msg}")
                if status == 404:
                    raise OddsApiError(f"introuvable ({safe_url}): {msg}")
                if status == 429 or status >= 500:
                    last_err = OddsApiError(f"HTTP {status}: {msg}")
                    log.warning("HTTP %s sur %s (essai %d)", status, safe_url, attempt + 1)
                else:
                    raise OddsApiError(f"HTTP {status}: {msg}")
            if attempt < self.max_retries:
                self.sleep(self.backoff_s * (2**attempt))
        raise last_err or OddsApiError("échec inconnu")

    def _update_quota(self, headers: dict[str, str]) -> None:
        def _int(name: str) -> int | None:
            v = headers.get(name)
            try:
                return int(float(v)) if v is not None else None
            except ValueError:
                return None

        rem, used, last = _int("x-requests-remaining"), _int("x-requests-used"), _int("x-requests-last")
        if rem is not None:
            self.quota.remaining = rem
        if used is not None:
            self.quota.used = used
        if last is not None:
            self.quota.last_cost = last
            self.credits_spent += last

    # -- Endpoints --------------------------------------------------------------------------
    def sports(self, all_sports: bool = False) -> list[dict]:
        return self._get("/v4/sports", {"all": "true" if all_sports else None})

    def events(self, sport: str) -> list[dict]:
        return self._get(f"/v4/sports/{sport}/events", {"dateFormat": "iso"})

    def odds(self, sport: str, markets: list[str], bookmakers: list[str]) -> list[Event]:
        data = self._get(
            f"/v4/sports/{sport}/odds",
            {
                "bookmakers": ",".join(bookmakers),
                "markets": ",".join(markets),
                "oddsFormat": "decimal",
                "dateFormat": "iso",
            },
        )
        return [e for e in (parse_event(d) for d in data) if e is not None]

    def scores(self, sport: str, days_from: int | None = 3) -> list[dict]:
        return self._get(f"/v4/sports/{sport}/scores", {"daysFrom": days_from, "dateFormat": "iso"})


def parse_event(d: dict) -> Event | None:
    """Convertit un événement JSON de l'API en `Event` (tolérant aux champs manquants)."""
    try:
        start = parse_ts(d["commence_time"])
        if start is None:
            return None
        ev = Event(
            id=str(d["id"]),
            sport_key=d.get("sport_key", ""),
            sport_title=d.get("sport_title", d.get("sport_key", "")),
            commence_time=start,
            home=d.get("home_team") or "",
            away=d.get("away_team") or "",
        )
    except (KeyError, TypeError):
        return None
    for b in d.get("bookmakers", []) or []:
        try:
            book = BookOdds(key=b["key"], title=b.get("title", b["key"]), last_update=parse_ts(b.get("last_update")))
            for m in b.get("markets", []) or []:
                outcomes = []
                for o in m.get("outcomes", []) or []:
                    price = o.get("price")
                    if not isinstance(price, (int, float)) or price <= 1.0:
                        continue
                    pt = o.get("point")
                    outcomes.append(Outcome(str(o.get("name", "")), float(price), float(pt) if pt is not None else None))
                if outcomes:
                    book.markets[m["key"]] = BookMarket(m["key"], outcomes, parse_ts(m.get("last_update")))
            if book.markets:
                ev.books[book.key] = book
        except (KeyError, TypeError):
            continue
    return ev
