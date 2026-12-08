"""Planificateur de crédits API : dépenser le quota là où il rapporte le plus.

Le plan gratuit de The Odds API donne 500 crédits/mois (~16/jour). Scanner tous les sports toutes
les 15 min est impossible ; on priorise donc :
  * les sports dont un match commence bientôt (les cotes sharp sont plus fiables près du coup
    d'envoi et c'est là que les cotes françaises sont le plus souvent en retard) ;
  * un intervalle de rafraîchissement minimal par sport qui dépend de l'imminence du prochain match ;
  * un budget quotidien = crédits restants (moins une réserve) / jours avant la remise à zéro.
La liste des matchs vient de l'endpoint `/events`, gratuit.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import datetime, timedelta

# (match le plus proche dans moins de X heures) -> intervalle minimal entre deux scans du sport
REFRESH_RULES: list[tuple[float, timedelta]] = [
    (1.0, timedelta(minutes=10)),
    (3.0, timedelta(minutes=20)),
    (12.0, timedelta(hours=1)),
    (24.0, timedelta(hours=3)),
    (72.0, timedelta(hours=8)),
]


@dataclass
class SportPlan:
    sport: str
    n_events: int
    soonest_h: float
    priority: float
    cost: int
    due: bool
    reason: str


def days_until_reset(now: datetime, reset_day: int) -> float:
    """Jours (fractionnaires) jusqu'au prochain renouvellement mensuel du quota."""
    year, month = now.year, now.month
    day = min(reset_day, calendar.monthrange(year, month)[1])
    target = now.replace(day=day, hour=0, minute=0, second=0, microsecond=0)
    if target <= now:
        month += 1
        if month > 12:
            month, year = 1, year + 1
        day = min(reset_day, calendar.monthrange(year, month)[1])
        target = target.replace(year=year, month=month, day=day)
    return max((target - now).total_seconds() / 86400, 0.25)


def daily_budget(remaining: int | None, now: datetime, reset_day: int, monthly_quota: int, reserve_pct: float) -> float:
    if remaining is None:
        remaining = monthly_quota
    usable = max(0.0, remaining - monthly_quota * reserve_pct)
    return usable / days_until_reset(now, reset_day)


def refresh_interval(soonest_h: float) -> timedelta | None:
    for limit, interval in REFRESH_RULES:
        if soonest_h <= limit:
            return interval
    return None


def plan(
    upcoming: dict[str, list[datetime]],
    last_scan: dict[str, str],
    now: datetime,
    cost_per_sport: dict[str, int],
    budget_left: float,
    max_sports: int,
    priority_weight: dict[str, float] | None = None,
) -> tuple[list[SportPlan], list[SportPlan]]:
    """Renvoie (sports à scanner maintenant, plan complet pour affichage/diagnostic)."""
    from .models import parse_ts

    priority_weight = priority_weight or {}
    plans: list[SportPlan] = []
    for sport, starts in upcoming.items():
        future = sorted(s for s in starts if s > now)
        cost = cost_per_sport.get(sport, 1)
        if not future:
            plans.append(SportPlan(sport, 0, float("inf"), 0.0, cost, False, "aucun match à venir"))
            continue
        soonest_h = (future[0] - now).total_seconds() / 3600
        within_24 = sum(1 for s in future if (s - now) <= timedelta(hours=24))
        interval = refresh_interval(soonest_h)
        if interval is None:
            plans.append(SportPlan(sport, len(future), soonest_h, 0.0, cost, False, "prochain match trop lointain"))
            continue
        last = parse_ts(last_scan.get(sport))
        due = last is None or now - last >= interval
        # Priorité : imminence (décroissance) × volume de matchs × poids configurable, / coût
        prio = (1.0 / (1.0 + soonest_h)) * (1 + within_24) ** 0.5 * priority_weight.get(sport, 1.0) / max(cost, 1)
        reason = "à rafraîchir" if due else f"scanné récemment (intervalle {int(interval.total_seconds() // 60)} min)"
        plans.append(SportPlan(sport, len(future), soonest_h, prio, cost, due, reason))

    plans.sort(key=lambda p: -p.priority)
    selected: list[SportPlan] = []
    spent = 0
    for p in plans:
        if not p.due or len(selected) >= max_sports:
            continue
        if spent + p.cost > budget_left:
            p.reason = "budget du jour atteint"
            continue
        selected.append(p)
        spent += p.cost
    return selected, plans
