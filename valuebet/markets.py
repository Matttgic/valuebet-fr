"""Regroupement des issues par « ligne » de marché et libellés français."""

from __future__ import annotations

from .models import BookMarket, Event, Outcome

SPORT_GROUPS = {
    "soccer": "Football",
    "basketball": "Basket",
    "tennis": "Tennis",
    "icehockey": "Hockey",
    "rugbyunion": "Rugby",
    "rugbyleague": "Rugby XIII",
    "americanfootball": "Football US",
    "baseball": "Baseball",
    "mma": "MMA",
    "boxing": "Boxe",
    "handball": "Handball",
    "volleyball": "Volley",
    "cricket": "Cricket",
    "aussierules": "Foot australien",
    "golf": "Golf",
}


def sport_group(sport_key: str) -> str:
    return SPORT_GROUPS.get(sport_key.split("_", 1)[0], sport_key.split("_", 1)[0].capitalize())


def _fmt_point(point: float) -> str:
    return f"{point:g}".replace(".", ",")


def line_key(market: str, outcome: Outcome, event: Event) -> str | None:
    """Clé identifiant une ligne : toutes les issues d'une même ligne sont exclusives et exhaustives."""
    if market == "h2h":
        return ""
    if outcome.point is None:
        return None
    if market == "totals":
        return f"{outcome.point:g}"
    if market == "spreads":
        if outcome.name == event.home:
            return f"{outcome.point:g}"
        if outcome.name == event.away:
            return f"{-outcome.point:g}"
        return None
    return None


def group_lines(market: BookMarket, event: Event) -> dict[str, dict[str, Outcome]]:
    """{ligne: {sélection: issue}}. Les doublons (même sélection, même ligne) gardent la meilleure cote."""
    lines: dict[str, dict[str, Outcome]] = {}
    for oc in market.outcomes:
        lk = line_key(market.key, oc, event)
        if lk is None or oc.price is None or oc.price <= 1.0:
            continue
        sel = lines.setdefault(lk, {})
        prev = sel.get(oc.name)
        if prev is None or oc.price > prev.price:
            sel[oc.name] = oc
    return lines


def expected_size(market: str) -> int | None:
    """Nombre d'issues attendu (None = 2 ou 3 selon le sport pour h2h)."""
    return 2 if market in ("totals", "spreads") else None


def market_label(market: str, point: float | None, n_outcomes: int) -> str:
    if market == "h2h":
        return "1N2" if n_outcomes == 3 else "Vainqueur"
    if market == "totals":
        return f"Plus/Moins {_fmt_point(point)}" if point is not None else "Plus/Moins"
    if market == "spreads":
        return "Handicap"
    return market


def selection_label(market: str, selection: str, point: float | None, event: Event) -> str:
    if market == "h2h":
        if selection.lower() == "draw":
            return "Match nul"
        return f"{selection} gagne"
    if market == "totals":
        if selection.lower() == "over":
            return f"Plus de {_fmt_point(point)}" if point is not None else "Plus"
        if selection.lower() == "under":
            return f"Moins de {_fmt_point(point)}" if point is not None else "Moins"
        return selection
    if market == "spreads" and point is not None:
        sign = "+" if point > 0 else ""
        return f"{selection} ({sign}{_fmt_point(point)})"
    return selection
