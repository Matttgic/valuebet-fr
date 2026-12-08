"""Collecte directe 100 % gratuite, sans clé API et sans quota :
  - Référence sharp : Pinnacle (API Guest publique Arcadia)
  - Cibles ANJ      : Parions Sport FDJ (base publique SQLite ZIP), Betclic FR (SSR), NetBet FR (SSR)

Aucun contournement d'anti-bot, aucun CAPTCHA, aucun proxy : seules les sources publiques
accessibles en HTTP GET standard sont interrogées.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime

from ..models import Event, utcnow
from . import betclic_direct, matcher, netbet_direct, parionssport_fdj, pinnacle_direct

log = logging.getLogger(__name__)


@dataclass
class DirectFetchResult:
    events: list[Event]
    pinnacle_events: int
    raw_counts: dict[str, int] = field(default_factory=dict)
    matched_counts: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


def collect(
    target_books: list[str] | None = None,
    timeout: float = 15.0,
    now: datetime | None = None,
) -> DirectFetchResult:
    """Collecte en parallèle Pinnacle et les bookmakers français directs, puis apparie les matchs."""
    now = now or utcnow()
    enabled = set(target_books or ["parionssport_fr", "betclic_fr", "netbet_fr"])

    errors: list[str] = []
    raw_targets: list[matcher.RawBookEvent] = []
    raw_counts: dict[str, int] = {}

    with ThreadPoolExecutor(max_workers=4) as pool:
        f_pin = pool.submit(pinnacle_direct.fetch_all, None, timeout, pinnacle_direct.urllib_transport, now)
        f_fdj = (
            pool.submit(parionssport_fdj.fetch, parionssport_fdj.OFFER_ZIP_URL, max(timeout, 20.0),
                        parionssport_fdj.urllib_transport, now)
            if "parionssport_fr" in enabled else None
        )
        f_betclic = (
            pool.submit(betclic_direct.fetch, None, timeout, 0.2, betclic_direct.urllib_transport,
                        betclic_direct.time.sleep, now)
            if "betclic_fr" in enabled else None
        )
        f_netbet = (
            pool.submit(netbet_direct.fetch, None, timeout, 0.2, netbet_direct.urllib_transport,
                        netbet_direct.time.sleep, now)
            if "netbet_fr" in enabled else None
        )

        ref_events, pin_errs = f_pin.result()
        errors.extend(pin_errs)

        for key, fut in (("parionssport_fr", f_fdj), ("betclic_fr", f_betclic), ("netbet_fr", f_netbet)):
            if fut is None:
                continue
            evs, errs = fut.result()
            raw_counts[key] = len(evs)
            raw_targets.extend(evs)
            errors.extend(errs)

    merged, matched = matcher.merge_into_reference(ref_events, raw_targets)
    # Ne garde que les événements ayant au moins 1 bookmaker cible français apparié (pour stats propres)
    with_target = [ev for ev in merged if any(k != "pinnacle" for k in ev.books)]
    log.info(
        "Collecte directe : %d matchs Pinnacle | bruts=%s | appariés=%s | matchs communs=%d",
        len(ref_events), raw_counts, matched, len(with_target),
    )
    return DirectFetchResult(
        events=with_target,
        pinnacle_events=len(ref_events),
        raw_counts=raw_counts,
        matched_counts=matched,
        errors=errors,
    )
