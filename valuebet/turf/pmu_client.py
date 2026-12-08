"""Client robuste (stdlib uniquement) pour l'API JSON publique du PMU.

Points d'accès utilisés :
  - Programme du jour : /rest/client/1/programme/DDMMYYYY
  - Partants & cotes  : /rest/client/1/programme/DDMMYYYY/R{num}/C{num}/participants

Les journées passées sont mises en cache disque (`.cache/pmu` par défaut) pour éviter tout
retéléchargement inutile lors des backtests. Le transport HTTP est injectable pour des tests 100 %
hors-ligne.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

BASE_URL = "https://online.turfinfo.api.pmu.fr/rest/client/1"
Transport = Callable[[str, float], tuple[int, bytes]]

try:
    from zoneinfo import ZoneInfo

    PARIS = ZoneInfo("Europe/Paris")
except Exception:  # pragma: no cover
    PARIS = timezone.utc  # type: ignore[assignment]


@dataclass
class Runner:
    num: int
    name: str
    status: str  # PARTANT | NON_PARTANT
    odds_live: float | None  # dernierRapportDirect (cote Simple Gagnant)
    odds_ref: float | None  # dernierRapportReference (cote de référence antérieure)
    starts: int = 0
    wins: int = 0
    places: int = 0
    finish: int | None = None  # 1 = gagnant, None si non classé / pas encore courue
    favorite: bool = False
    trend: float | None = None


@dataclass
class Race:
    day: date
    race_id: str  # ex. "R1C3"
    reunion: int
    course: int
    hippodrome: str
    country: str
    label: str
    start: datetime | None
    discipline: str
    distance: int
    status: str  # open | closed | done | cancelled
    winners: list[int] = field(default_factory=list)
    runners: list[Runner] = field(default_factory=list)

    @property
    def active_runners(self) -> list[Runner]:
        return [r for r in self.runners if r.status == "PARTANT"]

    @property
    def priced_runners(self) -> list[Runner]:
        return [r for r in self.active_runners if r.odds_live is not None and r.odds_live > 1.0]

    def takeout(self) -> float | None:
        """Taux de prélèvement implicite 1 - 1 / Σ(1/o_i) sur la course."""
        pr = self.priced_runners
        if len(pr) < 2:
            return None
        s = sum(1.0 / r.odds_live for r in pr if r.odds_live)
        return max(0.0, 1.0 - 1.0 / s) if s > 0 else None


def urllib_transport(url: str, timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "valuebet-fr/1.0 (research; +https://github.com)",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read() or b""


def _pmu_date(d: date) -> str:
    return d.strftime("%d%m%Y")


def _today_paris() -> date:
    return datetime.now(PARIS).date()


def _ms_to_dt(ms: Any) -> datetime | None:
    if not isinstance(ms, (int, float)) or ms <= 0:
        return None
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)


def _extract_rapport(obj: Any) -> tuple[float | None, bool, float | None]:
    if not isinstance(obj, dict):
        return None, False, None
    val = obj.get("rapport")
    odds = float(val) if isinstance(val, (int, float)) and val > 1.0 else None
    fav = bool(obj.get("favoris", False))
    tr = obj.get("nombreIndicateurTendance")
    trend = float(tr) if isinstance(tr, (int, float)) else None
    return odds, fav, trend


def _race_status(c: dict[str, Any], start: datetime | None, now: datetime) -> str:
    raw = str(c.get("statut") or c.get("categorieStatut") or "").upper()
    if "ANNUL" in raw or "REPORTE" in raw:
        return "cancelled"
    if c.get("arriveeDefinitive") or "DEFINITIVE" in raw or "FIN_COURSE" in raw:
        return "done"
    if start is not None and now >= start:
        return "closed"
    return "open"


def parse_programme(raw: dict[str, Any], day: date, now: datetime | None = None) -> list[Race]:
    """Parse la réponse JSON de `/programme/DDMMYYYY` en liste de `Race` (sans partants)."""
    now = now or datetime.now(timezone.utc)
    reunions = (raw.get("programme") or {}).get("reunions") or []
    races: list[Race] = []
    for reun in reunions:
        rnum = reun.get("numOfficiel")
        if not isinstance(rnum, int):
            continue
        hippo = ((reun.get("hippodrome") or {}).get("libelleCourt") or
                 (reun.get("hippodrome") or {}).get("libelleLong") or f"R{rnum}")
        country = (reun.get("pays") or {}).get("code") or ""
        for c in reun.get("courses") or []:
            cnum = c.get("numOrdre")
            if not isinstance(cnum, int):
                continue
            start = _ms_to_dt(c.get("heureDepart"))
            status = _race_status(c, start, now)
            winners: list[int] = []
            arr = c.get("ordreArrivee")
            if isinstance(arr, list) and arr and isinstance(arr[0], list):
                winners = [int(x) for x in arr[0] if isinstance(x, int)]
            races.append(
                Race(
                    day=day,
                    race_id=f"R{rnum}C{cnum}",
                    reunion=rnum,
                    course=cnum,
                    hippodrome=str(hippo),
                    country=str(country),
                    label=str(c.get("libelle") or c.get("libelleCourt") or f"Course {cnum}"),
                    start=start,
                    discipline=str(c.get("discipline") or "INCONNU"),
                    distance=int(c.get("distance") or 0),
                    status=status,
                    winners=winners,
                )
            )
    return races


def parse_participants(raw: dict[str, Any]) -> list[Runner]:
    """Parse `/participants` en liste de `Runner` (gère les non-partants et champs absents)."""
    out: list[Runner] = []
    for p in raw.get("participants") or []:
        num = p.get("numPmu")
        if not isinstance(num, int):
            continue
        status = str(p.get("statut") or "PARTANT").upper()
        if "NON" in status:
            status = "NON_PARTANT"
        else:
            status = "PARTANT"
        live, fav, trend = _extract_rapport(p.get("dernierRapportDirect"))
        ref, _, _ = _extract_rapport(p.get("dernierRapportReference"))
        fin = p.get("ordreArrivee")
        finish = int(fin) if isinstance(fin, int) and fin >= 1 else None
        out.append(
            Runner(
                num=num,
                name=str(p.get("nom") or f"N°{num}").strip(),
                status=status,
                odds_live=live,
                odds_ref=ref,
                starts=int(p.get("nombreCourses") or 0),
                wins=int(p.get("nombreVictoires") or 0),
                places=int(p.get("nombrePlaces") or 0),
                finish=finish,
                favorite=fav,
                trend=trend,
            )
        )
    out.sort(key=lambda r: r.num)
    return out


class PmuClient:
    def __init__(
        self,
        cache_dir: str | Path | None = ".cache/pmu",
        timeout: float = 15.0,
        min_delay_s: float = 0.06,
        max_retries: int = 2,
        transport: Transport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.timeout = timeout
        self.min_delay_s = min_delay_s
        self.max_retries = max_retries
        self.transport = transport or urllib_transport
        self.sleep = sleep
        self._lock = threading.Lock()
        self._last_req = 0.0

    def _throttle(self) -> None:
        if self.min_delay_s <= 0:
            return
        with self._lock:
            now = time.monotonic()
            wait = self.min_delay_s - (now - self._last_req)
            if wait > 0:
                self.sleep(wait)
            self._last_req = time.monotonic()

    def _get_json(self, path: str, cache_key: str | None = None) -> dict[str, Any] | None:
        cache_file: Path | None = None
        if self.cache_dir and cache_key:
            cache_file = self.cache_dir / f"{cache_key}.json"
            if cache_file.exists():
                try:
                    return json.loads(cache_file.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError):
                    pass

        url = f"{BASE_URL}{path}"
        for attempt in range(self.max_retries + 1):
            self._throttle()
            try:
                status, body = self.transport(url, self.timeout)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                log.debug("PMU réseau %s (essai %d): %s", path, attempt + 1, exc)
                status, body = 0, b""

            if status == 200 and body:
                try:
                    data = json.loads(body.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    return None
                if cache_file is not None:
                    cache_file.parent.mkdir(parents=True, exist_ok=True)
                    tmp = cache_file.with_suffix(".tmp")
                    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
                    tmp.replace(cache_file)
                return data
            if status in (204, 404):
                return None
            if attempt < self.max_retries:
                self.sleep(0.5 * (2**attempt))
        return None

    def fetch_programme(self, day: date, use_cache: bool | None = None) -> list[Race]:
        cacheable = (day < _today_paris()) if use_cache is None else use_cache
        key = f"{_pmu_date(day)}/programme" if cacheable else None
        raw = self._get_json(f"/programme/{_pmu_date(day)}", cache_key=key)
        if not raw:
            return []
        return parse_programme(raw, day)

    def fetch_participants(self, day: date, reunion: int, course: int, use_cache: bool | None = None) -> list[Runner]:
        cacheable = (day < _today_paris()) if use_cache is None else use_cache
        key = f"{_pmu_date(day)}/R{reunion}C{course}" if cacheable else None
        raw = self._get_json(f"/programme/{_pmu_date(day)}/R{reunion}/C{course}/participants", cache_key=key)
        if not raw:
            return []
        return parse_participants(raw)

    def fetch_day_races(
        self,
        day: date,
        *,
        only_finished: bool = False,
        only_france: bool = False,
        max_workers: int = 5,
        use_cache: bool | None = None,
    ) -> list[Race]:
        """Charge le programme d'une journée et les partants de chaque course en parallèle modéré."""
        races = self.fetch_programme(day, use_cache=use_cache)
        filtered = [
            r for r in races
            if r.status != "cancelled"
            and (not only_finished or r.status == "done")
            and (not only_france or r.country == "FRA")
        ]
        if not filtered:
            return []

        def _load(race: Race) -> Race:
            race.runners = self.fetch_participants(day, race.reunion, race.course, use_cache=use_cache)
            if not race.winners:
                race.winners = [p.num for p in race.runners if p.finish == 1]
            return race

        if max_workers <= 1 or len(filtered) <= 2:
            return [_load(r) for r in filtered]

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futs = [pool.submit(_load, r) for r in filtered]
            for f in as_completed(futs):
                f.result()
        filtered.sort(key=lambda r: (r.start or datetime.max.replace(tzinfo=timezone.utc), r.reunion, r.course))
        return filtered
