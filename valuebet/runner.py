"""Orchestration d'un cycle complet : planification → collecte → détection → suivi → alertes → export."""

from __future__ import annotations

import fnmatch
import logging
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import alerts as al
from . import budget
from . import bookmakers as bk
from . import tracker as tr
from .config import Config
from .engine import ScanResult, scan_events
from .export import write_opportunities, write_performance
from .models import Event, Opportunity, iso, parse_ts, utcnow
from .sources import demo
from .sources.theoddsapi import OddsApiError, TheOddsApi, estimate_cost
from .state import State

log = logging.getLogger(__name__)

EVENTS_TTL = timedelta(minutes=60)
SETTLE_EVERY = timedelta(hours=6)


@dataclass
class RunReport:
    source: str
    sports_scanned: list[str] = field(default_factory=list)
    credits_spent: int = 0
    quota_remaining: int | None = None
    daily_budget: float | None = None
    opportunities: int = 0
    suspects: int = 0
    alerts_sent: int = 0
    newly_tracked: int = 0
    settled: int = 0
    errors: list[str] = field(default_factory=list)
    plan: list[dict] = field(default_factory=list)

    def summary(self) -> str:
        q = "?" if self.quota_remaining is None else self.quota_remaining
        return (
            f"[{self.source}] sports scannés: {len(self.sports_scanned)} | crédits: {self.credits_spent} "
            f"(restants {q}) | value bets: {self.opportunities} (+{self.suspects} suspects) | "
            f"alertes: {self.alerts_sent} | suivis: +{self.newly_tracked} | réglés: {self.settled}"
            + (f" | erreurs: {'; '.join(self.errors)}" if self.errors else "")
        )


def line_of(opp: Opportunity) -> str:
    """Clé de ligne (cohérente avec markets.line_key) d'une opportunité."""
    if opp.market == "h2h" or opp.point is None:
        return ""
    if opp.market == "spreads":
        return f"{opp.point:g}" if opp.selection == opp.home else f"{-opp.point:g}"
    return f"{opp.point:g}"


def match_sports(active: list[dict], patterns: list[str]) -> list[str]:
    keys = [s["key"] for s in active if s.get("active", True) and not s.get("has_outrights", False)]
    return [k for k in keys if any(fnmatch.fnmatch(k, p) for p in patterns)]


def _spent_24h(sched: dict, now: datetime) -> float:
    log_ = [e for e in sched.get("spend_log", []) if (parse_ts(e[0]) or now) > now - timedelta(hours=24)]
    sched["spend_log"] = log_
    return float(sum(e[1] for e in log_))


def _record_spend(sched: dict, now: datetime, cost: int) -> None:
    if cost:
        sched.setdefault("spend_log", []).append([iso(now), cost])


def _merge_cached(state: State, fresh: dict[str, list[Opportunity]], now: datetime) -> list[dict]:
    """Les sports non rescannés ce cycle gardent leurs opportunités précédentes (si match à venir)."""
    cache: dict[str, dict] = state.scheduler.setdefault("opps_cache", {})
    for sport, opps in fresh.items():
        cache[sport] = {"scanned_at": iso(now), "opps": [o.to_dict() for o in opps]}
    out: list[dict] = []
    for sport in list(cache):
        entry = cache[sport]
        scanned = parse_ts(entry.get("scanned_at")) or now
        keep = [o for o in entry["opps"] if (parse_ts(o["commence_time"]) or now) > now]
        if not keep and now - scanned > timedelta(hours=24):
            del cache[sport]
            continue
        entry["opps"] = keep
        out.extend(keep)
    out.sort(key=lambda o: (-o["score"], -o["ev"]))
    return out


def _process(events: list[Event], cfg: Config, state: State, now: datetime, report: RunReport,
             fresh_sports: list[str], send_alerts: bool, poster: al.Poster | None) -> tuple[ScanResult, list[dict]]:
    res = scan_events(events, cfg, now, state.first_seen)
    for o in res.opportunities:
        state.first_seen.setdefault(o.id, iso(o.first_seen or now))
    # Nettoyage des premières détections de plus de 7 jours
    for k in [k for k, v in state.first_seen.items() if (parse_ts(v) or now) < now - timedelta(days=7)]:
        del state.first_seen[k]

    # Suivi automatique (paper trading + CLV) de toutes les opportunités valides (non suspectes, non périmées)
    for o in res.opportunities:
        if not o.suspect and "stale_target" not in o.flags and tr.track(state.tracked, o, line_of(o), now):
            report.newly_tracked += 1
    tr.update_closing(state.tracked, res.fair_lines, cfg.strategy.devig, now)

    # Alertes
    if send_alerts and al.channels_configured(cfg):
        new = al.select_new(res.opportunities, state.alerts, cfg, now)
        if new:
            stats = al.send_all(new, cfg, now, poster or al.http_post)
            if any(stats.values()):
                al.mark_sent(state.alerts, new, now)
                report.alerts_sent = len(new)
    al.prune_sent(state.alerts, now)

    by_sport: dict[str, list[Opportunity]] = {s: [] for s in fresh_sports}
    for o in res.opportunities:
        by_sport.setdefault(o.sport_key, []).append(o)
    merged = _merge_cached(state, by_sport, now)
    report.opportunities = sum(1 for o in merged if not o["suspect"])
    report.suspects = sum(1 for o in merged if o["suspect"])
    listed = [o for o in merged if not o["suspect"]]
    state.history.append({
        "ts": iso(now),
        "count": len(listed),
        "avg_ev": round(statistics.fmean(o["ev"] for o in listed), 5) if listed else 0.0,
    })
    return res, merged


def _compute_closest(events: list[Event], cfg: Config, now: datetime, limit: int = 15) -> list[dict]:
    """Calcule les marchés réels les plus proches du seuil de value (EV dans [-5 %, min_ev[)."""
    from dataclasses import replace

    probe_cfg = replace(cfg, strategy=replace(cfg.strategy, min_ev=-0.05))
    probe = scan_events(events, probe_cfg, now)
    cands = [o for o in probe.opportunities if not o.suspect and o.ev < cfg.strategy.min_ev]
    cands.sort(key=lambda o: -o.ev)
    return [o.to_dict() for o in cands[:limit]]


def _strip_demo_state(state: State) -> None:
    """Nettoie les entrées synthétiques si le dossier state contenait une exécution démo précédente."""
    for k in [k for k, v in state.tracked.items() if k.startswith("demo_") or str(v.get("event_id", "")).startswith("demo")]:
        del state.tracked[k]
    cache = state.scheduler.get("opps_cache")
    if isinstance(cache, dict):
        for sk in list(cache):
            cache[sk]["opps"] = [o for o in cache[sk].get("opps", []) if not str(o.get("event_id", "")).startswith("demo")]
            if not cache[sk]["opps"]:
                del cache[sk]


def _finish(cfg: Config, state: State, res: ScanResult, merged: list[dict], report: RunReport, now: datetime,
            quota: dict, closest: list[dict] | None = None) -> None:
    tr.expire_stale(state.tracked, now)
    tr.prune(state.tracked)
    books_meta = []
    for key in cfg.strategy.target_books + cfg.strategy.reference_books:
        meta = bk.get(key)
        st = res.book_stats.get(key, {})
        books_meta.append({
            "key": key, "title": meta.title, "role": meta.role, "url": meta.url, "color": meta.color,
            "events": st.get("events"), "avg_margin": st.get("avg_margin"),
            "opportunities": sum(1 for o in merged if o["bookmaker"] == key and not o["suspect"]),
        })
    stats = {
        "events_scanned": res.events_scanned,
        "markets_scanned": res.markets_scanned,
        "opportunities": report.opportunities,
        "suspects": report.suspects,
        "sports_scanned": len(report.sports_scanned),
        "rejected": res.rejected,
    }
    write_opportunities(cfg, now, report.source, merged, stats, books_meta, state.history[-200:], quota,
                        report.errors, report.plan, closest=closest)
    write_performance(cfg, now, tr.performance(state.tracked, cfg.staking.bankroll, now))
    state.save()


def run_direct(cfg: Config, now: datetime | None = None, send_alerts: bool = True,
               poster: al.Poster | None = None, events_override: list[Event] | None = None) -> RunReport:
    """Cycle complet 100 % gratuit, sans clé API ni quota (Pinnacle + FDJ + Unibet + NetBet + Betclic + ESPN scores)."""
    from .sources import direct, espn_scores

    now = now or utcnow()
    state = State(cfg.paths.state_dir)
    _strip_demo_state(state)
    report = RunReport(source="direct")

    # 1. Règlement automatique gratuit des paris suivis terminés via l'API publique ESPN (au plus toutes les 2 h)
    if events_override is None and any(r.get("result") == "pending" for r in state.tracked.values()):
        last_espn = parse_ts(state.scheduler.get("last_espn_settle"))
        if last_espn is None or now - last_espn >= timedelta(hours=2):
            try:
                finished, espn_errs = espn_scores.fetch_scores_for_pending(
                    state.tracked, now=now, timeout=min(cfg.api.timeout_s, 12.0)
                )
                if finished:
                    report.settled += tr.apply_matched_scores(state.tracked, finished)
                state.scheduler["last_espn_settle"] = iso(now)
                if espn_errs:
                    log.debug("ESPN scores erreurs mineures : %s", "; ".join(espn_errs[:3]))
            except Exception as exc:
                log.warning("ESPN scores indisponible : %s", exc)

    # 2. Collecte directe en parallèle des cotes Pinnacle + bookmakers ANJ
    if events_override is not None:
        events = events_override
    else:
        fetched = direct.collect(target_books=cfg.strategy.target_books, timeout=cfg.api.timeout_s, now=now)
        events = fetched.events
        report.errors.extend(fetched.errors)

    sports = sorted({e.sport_key for e in events})
    report.sports_scanned = sports
    # En collecte directe tous les matchs sont frais : on remplace le cache pour éviter les vieux résidus
    state.scheduler["opps_cache"] = {}
    res, merged = _process(events, cfg, state, now, report, sports, send_alerts=send_alerts, poster=poster)
    closest = _compute_closest(events, cfg, now)
    quota = {"remaining": None, "used": 0, "last_cost": 0, "daily_budget": None, "mode": "direct-unlimited"}
    _finish(cfg, state, res, merged, report, now, quota, closest=closest)
    return report


def run_demo(cfg: Config, now: datetime | None = None, seed: int | None = None) -> RunReport:
    """Cycle complet sur données synthétiques (aucune clé requise)."""
    now = now or utcnow()
    state = State(cfg.paths.state_dir)
    report = RunReport(source="demo")
    if not state.tracked:
        state.tracked.update(demo.simulate_history(cfg, now))
    if not state.history:
        for i, cnt in enumerate((4, 6, 5, 8, 7, 10, 9, 6, 8, 11, 9, 7)):
            ts = now - timedelta(minutes=15 * (12 - i))
            state.history.append({"ts": iso(ts), "count": cnt, "avg_ev": round(0.038 + (cnt % 4) * 0.004, 4)})
    events = demo.generate(seed if seed is not None else int(now.timestamp() // 900), now)
    sports = sorted({e.sport_key for e in events})
    report.sports_scanned = sports
    res, merged = _process(events, cfg, state, now, report, sports, send_alerts=False, poster=None)
    _finish(cfg, state, res, merged, report, now, {"remaining": None, "used": None, "last_cost": 0, "daily_budget": None})
    return report


def run_api(cfg: Config, now: datetime | None = None, client: TheOddsApi | None = None, send_alerts: bool = True,
            poster: al.Poster | None = None, force_sports: list[str] | None = None) -> RunReport:
    """Cycle complet sur The Odds API, en respectant le budget de crédits."""
    now = now or utcnow()
    state = State(cfg.paths.state_dir)
    sched = state.scheduler
    report = RunReport(source="the-odds-api")
    client = client or TheOddsApi(cfg.api.api_key, cfg.api.base_url, cfg.api.timeout_s)
    books = list(dict.fromkeys(cfg.strategy.reference_books + cfg.strategy.target_books))
    events: list[Event] = []

    try:
        # 1. Sports actifs (gratuit) puis matchs à venir (gratuit, mis en cache 1 h)
        active = client.sports()
        sports = force_sports or match_sports(active, cfg.api.sports)
        ev_cache: dict[str, dict] = sched.setdefault("events_cache", {})
        upcoming: dict[str, list[datetime]] = {}
        for sport in sports:
            entry = ev_cache.get(sport)
            if not entry or now - (parse_ts(entry["fetched_at"]) or now - EVENTS_TTL * 2) >= EVENTS_TTL:
                try:
                    lst = client.events(sport)
                except OddsApiError as e:
                    report.errors.append(f"events {sport}: {e}")
                    continue
                entry = {"fetched_at": iso(now), "starts": [x.get("commence_time") for x in lst]}
                ev_cache[sport] = entry
            upcoming[sport] = [t for t in (parse_ts(s) for s in entry["starts"]) if t]
        for k in [k for k in ev_cache if k not in sports]:
            del ev_cache[k]

        remaining = client.quota.remaining if client.quota.remaining is not None else sched.get("quota_remaining")
        daily = budget.daily_budget(remaining, now, cfg.api.quota_reset_day, cfg.api.monthly_quota, cfg.api.reserve_pct)
        report.daily_budget = round(daily, 2)
        left = daily - _spent_24h(sched, now)

        # 2. Règlement des paris suivis (/scores, 2 crédits), au plus toutes les 6 h par sport
        last_settle: dict[str, str] = sched.setdefault("last_settle", {})
        for sport in sorted(tr.sports_to_settle(state.tracked, now)):
            last = parse_ts(last_settle.get(sport))
            if last and now - last < SETTLE_EVERY:
                continue
            if left < 2:
                break
            try:
                scores = client.scores(sport, days_from=3)
            except OddsApiError as e:
                report.errors.append(f"scores {sport}: {e}")
                continue
            cost = client.quota.last_cost or 2
            _record_spend(sched, now, cost)
            report.credits_spent += cost
            left -= cost
            last_settle[sport] = iso(now)
            report.settled += tr.apply_scores(state.tracked, scores)

        # 3. Planification et collecte des cotes
        def markets_for(sport: str) -> list[str]:
            m = list(cfg.api.markets)
            for prefix, extra in cfg.api.extra_markets.items():
                if sport.startswith(prefix):
                    m += [x for x in extra if x not in m]
            return m

        costs = {s: estimate_cost(len(markets_for(s)), len(books)) for s in upcoming}
        if force_sports:
            selected = [budget.SportPlan(s, 0, 0, 1, costs.get(s, 1), True, "forcé") for s in force_sports]
        else:
            selected, full = budget.plan(upcoming, sched.setdefault("last_scan", {}), now, costs, left,
                                         cfg.api.max_sports_per_run)
            report.plan = [
                {"sport": p.sport, "events": p.n_events,
                 "soonest_h": None if p.soonest_h == float("inf") else round(p.soonest_h, 2),
                 "cost": p.cost, "selected": p in selected, "reason": p.reason}
                for p in full
            ]
        for p in selected:
            try:
                evs = client.odds(p.sport, markets_for(p.sport), books)
            except OddsApiError as e:
                report.errors.append(f"odds {p.sport}: {e}")
                continue
            cost = client.quota.last_cost if client.quota.last_cost is not None else p.cost
            _record_spend(sched, now, cost)
            report.credits_spent += cost
            sched.setdefault("last_scan", {})[p.sport] = iso(now)
            report.sports_scanned.append(p.sport)
            events.extend(evs)
    except OddsApiError as e:
        report.errors.append(str(e))
        log.error("%s", e)

    if client.quota.remaining is not None:
        sched["quota_remaining"] = client.quota.remaining
        sched["quota_used"] = client.quota.used
    report.quota_remaining = sched.get("quota_remaining")
    res, merged = _process(events, cfg, state, now, report, report.sports_scanned, send_alerts, poster)
    quota = {"remaining": report.quota_remaining, "used": sched.get("quota_used"),
             "last_cost": report.credits_spent, "daily_budget": report.daily_budget}
    _finish(cfg, state, res, merged, report, now, quota)
    return report
