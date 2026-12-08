"""Structures de données normalisées, indépendantes de la source de cotes."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_ts(value: str | None) -> datetime | None:
    """Parse un horodatage ISO-8601 (accepte le suffixe Z)."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class Outcome:
    name: str
    price: float
    point: float | None = None


@dataclass
class BookMarket:
    key: str  # h2h | totals | spreads
    outcomes: list[Outcome]
    last_update: datetime | None = None


@dataclass
class BookOdds:
    key: str
    title: str
    last_update: datetime | None
    markets: dict[str, BookMarket] = field(default_factory=dict)


@dataclass
class Event:
    id: str
    sport_key: str
    sport_title: str
    commence_time: datetime
    home: str
    away: str
    books: dict[str, BookOdds] = field(default_factory=dict)

    @property
    def name(self) -> str:
        return f"{self.home} – {self.away}"


@dataclass
class Opportunity:
    """Une value bet détectée (sérialisée telle quelle vers opportunities.json)."""

    id: str
    sport_key: str
    sport_title: str
    sport_group: str
    event_id: str
    home: str
    away: str
    commence_time: datetime
    market: str
    market_label: str
    selection: str
    selection_label: str
    point: float | None
    bookmaker: str
    bookmaker_title: str
    bookmaker_url: str
    odds: float
    fair_prob: float
    fair_odds: float
    ev: float
    robust: bool
    ev_by_method: dict[str, float]
    kelly: float
    stake: float
    grade: str
    score: int
    suspect: bool
    flags: list[str]
    reference: dict
    other_books: list[dict]
    first_seen: datetime | None
    odds_updated_at: datetime | None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "sport_key": self.sport_key,
            "sport_title": self.sport_title,
            "sport_group": self.sport_group,
            "event_id": self.event_id,
            "home": self.home,
            "away": self.away,
            "commence_time": iso(self.commence_time),
            "market": self.market,
            "market_label": self.market_label,
            "selection": self.selection,
            "selection_label": self.selection_label,
            "point": self.point,
            "bookmaker": self.bookmaker,
            "bookmaker_title": self.bookmaker_title,
            "bookmaker_url": self.bookmaker_url,
            "odds": round(self.odds, 3),
            "fair_prob": round(self.fair_prob, 5),
            "fair_odds": round(self.fair_odds, 3),
            "ev": round(self.ev, 5),
            "robust": self.robust,
            "ev_by_method": {k: round(v, 5) for k, v in self.ev_by_method.items()},
            "kelly": round(self.kelly, 5),
            "stake": round(self.stake, 2),
            "grade": self.grade,
            "score": self.score,
            "suspect": self.suspect,
            "flags": list(self.flags),
            "reference": self.reference,
            "other_books": self.other_books,
            "first_seen": iso(self.first_seen),
            "odds_updated_at": iso(self.odds_updated_at),
        }
