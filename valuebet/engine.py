"""Moteur de détection des value bets.

Principe (méthode « sharp vs soft ») :
  1. Pour chaque marché d'un événement, on prend la cote du bookmaker de référence (Pinnacle, et
     éventuellement Betfair Exchange) ; on retire sa marge (dévig) → probabilité juste p.
  2. Pour chaque bookmaker français agréé (Winamax, Betclic…) proposant la même issue à la cote o,
     l'espérance est EV = p × o − 1.
  3. On garde les EV ≥ seuil, après une batterie de garde-fous (marge de la référence, fraîcheur des
     cotes, fenêtre horaire, plage de cotes, détection des cotes aberrantes, robustesse multi-méthode).
"""

from __future__ import annotations

import hashlib
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import bookmakers as bk
from . import devig as dv
from . import markets as mk
from .config import Config
from .models import BookOdds, Event, Opportunity, Outcome, utcnow
from .staking import stake as compute_stake

NEAR_KICKOFF = timedelta(hours=3)


@dataclass
class FairLine:
    """Probabilités justes d'une ligne de marché, d'après la référence."""

    event_id: str
    market: str
    line: str
    point_by_selection: dict[str, float | None]
    selections: list[str]
    probs: dict[str, dict[str, float]]  # méthode -> sélection -> proba
    ref_books: list[str]
    ref_odds: dict[str, float]  # cotes brutes de la référence principale
    ref_margin: float
    ref_age_s: float | None

    def prob(self, selection: str, method: str) -> float:
        return self.probs[method][selection]


@dataclass
class ScanResult:
    opportunities: list[Opportunity] = field(default_factory=list)
    fair_lines: dict[tuple[str, str, str], FairLine] = field(default_factory=dict)
    events_scanned: int = 0
    markets_scanned: int = 0
    suspects: int = 0
    rejected: dict[str, int] = field(default_factory=dict)
    book_stats: dict[str, dict] = field(default_factory=dict)

    def reject(self, reason: str) -> None:
        self.rejected[reason] = self.rejected.get(reason, 0) + 1


def opportunity_id(event_id: str, market: str, line: str, selection: str, book: str) -> str:
    raw = f"{event_id}|{market}|{line}|{selection}|{book}"
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


def _age_s(book: BookOdds, market_key: str, now: datetime) -> float | None:
    m = book.markets.get(market_key)
    ts = (m.last_update if m and m.last_update else None) or book.last_update
    if ts is None:
        return None
    return max(0.0, (now - ts).total_seconds())


def build_fair_line(
    event: Event, market: str, line: str, cfg: Config, now: datetime, result: ScanResult | None = None
) -> FairLine | None:
    """Construit la ligne juste à partir des bookmakers de référence disponibles et valides."""
    s = cfg.strategy
    # Sur le football (1N2), un bookmaker référence sans « Draw » est incomplet ; sur les sports US/glace
    # (NHL, NBA, rugby), un bookmaker cible 3 issues (temps rég.) ne doit pas invalider Pinnacle 2 issues (OT inclus).
    is_soccer = event.sport_key.startswith("soccer")
    ref_set = set(s.reference_books)
    has_draw = any(
        "Draw" in sel
        for bkey, b in event.books.items()
        if (is_soccer or bkey in ref_set) and market in b.markets
        for sel in mk.group_lines(b.markets[market], event).values()
    ) if market == "h2h" else False

    valid: list[tuple[str, dict[str, Outcome], float, float | None]] = []
    canonical: list[str] | None = None
    for ref in s.reference_books:
        book = event.books.get(ref)
        if not book or market not in book.markets:
            continue
        lines = mk.group_lines(book.markets[market], event)
        sel = lines.get(line)
        if not sel or len(sel) < 2:
            continue
        exp = mk.expected_size(market)
        if exp is not None and len(sel) != exp:
            continue
        if market == "h2h" and has_draw and "Draw" not in sel:
            if result:
                result.reject("ref_missing_draw")
            continue
        age = _age_s(book, market, now)
        if age is not None and age > s.max_ref_age_min * 60:
            if result:
                result.reject("ref_stale")
            continue
        names = sorted(sel)
        if canonical is None:
            canonical = names
        elif names != canonical:
            continue
        try:
            margin = dv.overround([sel[n].price for n in names])
        except dv.DevigError:
            continue
        if margin > s.max_ref_margin:
            if result:
                result.reject("ref_margin_too_high")
            continue
        valid.append((ref, sel, margin, age))

    if not valid or canonical is None:
        return None

    weights = [s.reference_weights.get(ref, 1.0) for ref, *_ in valid]
    probs: dict[str, dict[str, float]] = {}
    for method in dv.METHODS:
        sets = [dv.devig([sel[n].price for n in canonical], method) for _, sel, _, _ in valid]
        combined = dv.combine(sets, weights) if len(sets) > 1 else sets[0]
        probs[method] = dict(zip(canonical, combined))

    main_ref, main_sel, main_margin, main_age = valid[0]
    return FairLine(
        event_id=event.id,
        market=market,
        line=line,
        point_by_selection={n: main_sel[n].point for n in canonical},
        selections=canonical,
        probs=probs,
        ref_books=[v[0] for v in valid],
        ref_odds={n: main_sel[n].price for n in canonical},
        ref_margin=main_margin,
        ref_age_s=main_age,
    )


def _grade(primary_sharp: bool, robust: bool, margin: float, stale: bool) -> str:
    if primary_sharp and robust and margin <= 0.045 and not stale:
        return "A"
    if robust or (primary_sharp and margin <= 0.07 and not stale):
        return "B"
    return "C"


def _score(ev: float, grade: str, robust: bool, near: bool, stale: bool, suspect: bool) -> int:
    if suspect:
        return 0
    sc = min(ev / 0.10, 1.0) * 50
    sc += {"A": 25, "B": 15, "C": 5}[grade]
    sc += 10 if robust else 0
    sc += 10 if near else 0
    sc -= 15 if stale else 0
    return int(max(0, min(100, round(sc))))


def scan_events(
    events: list[Event],
    cfg: Config,
    now: datetime | None = None,
    first_seen: dict[str, str] | None = None,
) -> ScanResult:
    """Analyse une liste d'événements et renvoie les value bets + lignes justes (pour la CLV)."""
    from .models import parse_ts

    now = now or utcnow()
    s, k = cfg.strategy, cfg.staking
    first_seen = first_seen or {}
    res = ScanResult()
    margins: dict[str, list[float]] = {b: [] for b in s.target_books}
    covered: dict[str, set[str]] = {b: set() for b in s.target_books}
    primary = s.reference_books[0]

    for ev in events:
        res.events_scanned += 1
        start = ev.commence_time
        mins_to_start = (start - now).total_seconds() / 60
        in_window = s.min_minutes_before_start <= mins_to_start <= s.max_hours_ahead * 60

        market_keys = sorted({m for b in ev.books.values() for m in b.markets})
        for market in market_keys:
            all_lines: set[str] = set()
            for b in ev.books.values():
                if market in b.markets:
                    all_lines |= set(mk.group_lines(b.markets[market], ev))
            for line in sorted(all_lines):
                res.markets_scanned += 1
                fair = build_fair_line(ev, market, line, cfg, now, res)
                if fair is None:
                    res.reject("no_reference")
                    continue
                res.fair_lines[(ev.id, market, line)] = fair
                # Collecte des cotes cibles pour cette ligne.
                target_lines: dict[str, dict[str, Outcome]] = {}
                for tb in s.target_books:
                    book = ev.books.get(tb)
                    if not book or market not in book.markets:
                        continue
                    sel = mk.group_lines(book.markets[market], ev).get(line)
                    if not sel:
                        continue
                    covered[tb].add(ev.id)
                    if sorted(sel) != fair.selections:
                        res.reject("selection_mismatch")
                        continue
                    target_lines[tb] = sel
                    if market == "h2h":
                        try:
                            margins[tb].append(dv.overround([o.price for o in sel.values()]))
                        except dv.DevigError:
                            pass
                if not in_window:
                    if target_lines:
                        res.reject("outside_time_window")
                    continue

                for selection in fair.selections:
                    prices = {tb: sl[selection].price for tb, sl in target_lines.items()}
                    if not prices:
                        continue
                    best = max(prices.values())
                    for tb, odds in prices.items():
                        ev_by = {m: dv.expected_value(fair.prob(selection, m), odds) for m in dv.METHODS}
                        p = fair.prob(selection, s.devig)
                        ev_val = ev_by[s.devig]
                        primary_sharp = fair.ref_books[0] == primary
                        threshold = s.min_ev if primary_sharp else max(s.min_ev, s.secondary_ref_min_ev)
                        if ev_val < threshold:
                            continue
                        if not s.min_odds <= odds <= s.max_odds:
                            res.reject("odds_out_of_range")
                            continue
                        robust = min(ev_by.values()) > 0
                        if s.require_robust and not robust:
                            res.reject("not_robust")
                            continue
                        book = ev.books[tb]
                        age = _age_s(book, market, now)
                        stale = age is not None and age > s.max_target_age_min * 60
                        peers = [o for b2, o in prices.items() if b2 != tb]
                        outlier = bool(peers) and odds > 1.3 * statistics.median(peers) and ev_val > 0.10
                        suspect = ev_val > s.max_ev or outlier
                        near = timedelta(0) <= start - now <= NEAR_KICKOFF
                        flags: list[str] = []
                        if near:
                            flags.append("near_kickoff")
                        if stale:
                            flags.append("stale_target")
                        if not primary_sharp:
                            flags.append("thin_reference")
                        if odds >= best and len(prices) > 1:
                            flags.append("best_price")
                        if odds >= 4.0:
                            flags.append("high_odds")
                        if outlier:
                            flags.append("outlier")
                        grade = _grade(primary_sharp, robust, fair.ref_margin, stale)
                        frac, amount = compute_stake(
                            p, odds, k.bankroll, k.kelly_fraction, k.max_stake_pct, k.round_to, k.min_stake
                        )
                        point = fair.point_by_selection.get(selection)
                        if market == "spreads":
                            point = target_lines[tb][selection].point
                        oid = opportunity_id(ev.id, market, line, selection, tb)
                        meta = bk.get(tb, book.title)
                        others = sorted(
                            (
                                {"book": b2, "title": bk.get(b2, ev.books[b2].title).title, "odds": o}
                                for b2, o in prices.items()
                                if b2 != tb
                            ),
                            key=lambda d: -d["odds"],
                        )
                        opp = Opportunity(
                            id=oid,
                            sport_key=ev.sport_key,
                            sport_title=ev.sport_title,
                            sport_group=mk.sport_group(ev.sport_key),
                            event_id=ev.id,
                            home=ev.home,
                            away=ev.away,
                            commence_time=start,
                            market=market,
                            market_label=mk.market_label(market, point, len(fair.selections)),
                            selection=selection,
                            selection_label=mk.selection_label(market, selection, point, ev),
                            point=point,
                            bookmaker=tb,
                            bookmaker_title=meta.title,
                            bookmaker_url=meta.url,
                            odds=odds,
                            fair_prob=p,
                            fair_odds=dv.fair_odds(p),
                            ev=ev_val,
                            robust=robust,
                            ev_by_method=ev_by,
                            kelly=0.0 if suspect else frac,
                            stake=0.0 if suspect else amount,
                            grade=grade,
                            score=_score(ev_val, grade, robust, near, stale, suspect),
                            suspect=suspect,
                            flags=flags,
                            reference={
                                "books": fair.ref_books,
                                "odds": fair.ref_odds,
                                "margin": round(fair.ref_margin, 5),
                                "method": s.devig,
                                "age_s": None if fair.ref_age_s is None else int(fair.ref_age_s),
                            },
                            other_books=others,
                            first_seen=parse_ts(first_seen.get(oid)) or now,
                            odds_updated_at=(book.markets[market].last_update or book.last_update),
                        )
                        if suspect:
                            res.suspects += 1
                        res.opportunities.append(opp)

    res.opportunities.sort(key=lambda o: (-o.score, -o.ev))
    for tb in s.target_books:
        m = margins[tb]
        res.book_stats[tb] = {
            "events": len(covered[tb]),
            "avg_margin": round(statistics.fmean(m), 5) if m else None,
            "opportunities": sum(1 for o in res.opportunities if o.bookmaker == tb and not o.suspect),
        }
    return res
