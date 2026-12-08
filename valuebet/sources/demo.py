"""Source de démonstration : marché synthétique réaliste et déterministe (graine).

Sert à faire tourner tout le pipeline sans clé API (site de démo, tests d'intégration).
Les « vraies » probabilités sont tirées au hasard ; Pinnacle cote avec ~2,5 % de marge, les
bookmakers français avec 6-12 % de marge et un bruit qui crée parfois de la value.
"""

from __future__ import annotations

import random
from datetime import datetime, timedelta

from ..models import BookMarket, BookOdds, Event, Outcome, utcnow

FIXTURES = [
    ("soccer_france_ligue_one", "Ligue 1", [("Paris Saint Germain", "Lyon"), ("Marseille", "Lille"), ("Monaco", "Nice"),
                                             ("Lens", "Rennes"), ("Nantes", "Strasbourg"), ("Brest", "Toulouse")]),
    ("soccer_epl", "Premier League", [("Arsenal", "Chelsea"), ("Liverpool", "Manchester City"),
                                      ("Tottenham Hotspur", "Newcastle United"), ("Aston Villa", "Brighton and Hove Albion")]),
    ("soccer_spain_la_liga", "La Liga", [("Real Madrid", "Sevilla"), ("Barcelona", "Villarreal"), ("Atlético Madrid", "Real Betis")]),
    ("soccer_uefa_champs_league", "UEFA Champions League", [("Bayern Munich", "Inter Milan"), ("Paris Saint Germain", "Benfica")]),
    ("basketball_nba", "NBA", [("Boston Celtics", "Denver Nuggets"), ("Los Angeles Lakers", "Golden State Warriors"),
                               ("San Antonio Spurs", "Oklahoma City Thunder")]),
    ("tennis_atp_finals", "ATP Finals", [("Carlos Alcaraz", "Jannik Sinner"), ("Alexander Zverev", "Arthur Fils")]),
    ("rugbyunion_france_top14", "Top 14", [("Stade Toulousain", "Stade Rochelais"), ("Racing 92", "Toulon")]),
    ("icehockey_nhl", "NHL", [("Montréal Canadiens", "Toronto Maple Leafs")]),
]

TARGETS = {"winamax_fr": "Winamax", "betclic_fr": "Betclic", "unibet_fr": "Unibet", "pmu_fr": "PMU", "netbet_fr": "NetBet"}


def _price(p: float, margin: float, rng: random.Random, noise: float) -> float:
    """Cote = 1 / (p × (1+marge)) bruitée, arrondie au centième (comme les books)."""
    q = p * (1 + margin) * (1 + rng.gauss(0, noise))
    q = min(max(q, 0.01), 0.97)
    return round(max(1.01, 1.0 / q), 2)


def _probs(rng: random.Random, three_way: bool) -> list[float]:
    if three_way:
        home = rng.uniform(0.2, 0.7)
        draw = rng.uniform(0.18, 0.3)
        draw = min(draw, 0.95 - home)
        return [home, draw, 1 - home - draw]
    a = rng.uniform(0.2, 0.8)
    return [a, 1 - a]


def generate(seed: int = 7, now: datetime | None = None, with_totals: bool = True) -> list[Event]:
    rng = random.Random(seed)
    now = now or utcnow()
    events: list[Event] = []
    n = 0
    for sport_key, title, matches in FIXTURES:
        three = sport_key.startswith("soccer")
        for home, away in matches:
            n += 1
            start = (now + timedelta(minutes=rng.randint(25, 60 * 60))).replace(second=0, microsecond=0)
            ev = Event(f"demo{n:04d}", sport_key, title, start, home, away)
            probs = _probs(rng, three)
            names = [home, "Draw", away] if three else [home, away]
            total_p = rng.uniform(0.4, 0.6)
            total_line = 2.5 if three else (220.5 if sport_key.startswith("basketball") else 0)
            fresh = now - timedelta(seconds=rng.randint(20, 240))

            def book(key: str, btitle: str, margin: float, noise: float) -> BookOdds:
                b = BookOdds(key, btitle, fresh)
                b.markets["h2h"] = BookMarket(
                    "h2h", [Outcome(nm, _price(p, margin, rng, noise)) for nm, p in zip(names, probs)], fresh
                )
                if with_totals and total_line:
                    b.markets["totals"] = BookMarket(
                        "totals",
                        [
                            Outcome("Over", _price(total_p, margin, rng, noise), total_line),
                            Outcome("Under", _price(1 - total_p, margin, rng, noise), total_line),
                        ],
                        fresh,
                    )
                return b

            ev.books["pinnacle"] = book("pinnacle", "Pinnacle", 0.025, 0.004)
            if rng.random() < 0.6:
                ev.books["betfair_ex_eu"] = book("betfair_ex_eu", "Betfair", 0.015, 0.008)
            for key, btitle in TARGETS.items():
                if rng.random() < 0.85:
                    # Bruit réaliste + quelques décalages de cotes (retards de mise à jour FR)
                    ev.books[key] = book(key, btitle, rng.uniform(0.055, 0.105), 0.030)
            # Sur ~28 % des matchs, un bookmaker FR est en retard sur une baisse de cote sharp
            if rng.random() < 0.28:
                lag_book = rng.choice([k for k in TARGETS if k in ev.books])
                idx = rng.randrange(len(names))
                boost = rng.uniform(1.07, 1.15)
                oc = ev.books[lag_book].markets["h2h"].outcomes[idx]
                ev.books[lag_book].markets["h2h"].outcomes[idx] = Outcome(
                    oc.name, round(min(7.5, oc.price * boost), 2), oc.point
                )
            events.append(ev)

    # Injecte volontairement 1 cote aberrante (« suspect ») sur le dernier match pour montrer le garde-fou
    if events:
        last_ev = events[-1]
        for key in TARGETS:
            if key in last_ev.books and "h2h" in last_ev.books[key].markets:
                oc = last_ev.books[key].markets["h2h"].outcomes[0]
                last_ev.books[key].markets["h2h"].outcomes[0] = Outcome(
                    oc.name, round(min(7.8, oc.price * 1.48), 2), oc.point
                )
                break
    return events


def simulate_history(cfg, now: datetime, n: int = 85, seed: int = 42) -> dict[str, dict]:
    """Génère un historique synthétique réaliste de paper trading (pour le mode démo uniquement)."""
    from .. import markets as mk
    from ..models import iso
    from ..staking import kelly_stake_fraction

    rng = random.Random(seed)
    books = list(TARGETS.items())
    flat_fixtures = [(sk, st, h, a) for sk, st, ms in FIXTURES for h, a in ms]
    tracked: dict[str, dict] = {}

    for i in range(n):
        sk, st, home, away = rng.choice(flat_fixtures)
        bkey, btitle = rng.choice(books)
        hours_ago = (n - i) * 3.8 + rng.uniform(0.5, 2.5)
        commence = now - timedelta(hours=hours_ago)
        alerted = commence - timedelta(hours=rng.uniform(0.5, 6.0))
        three = sk.startswith("soccer")
        market = "h2h" if rng.random() < 0.72 else "totals"

        fair_p = rng.uniform(0.22, 0.68)
        true_edge = rng.uniform(0.025, 0.085)
        odds = round(max(1.35, min(6.5, (1.0 + true_edge) / fair_p)), 2)
        ev = fair_p * odds - 1.0
        # La cote de clôture suit la vraie probabilité avec un peu de bruit de marché
        close_p = min(0.95, max(0.05, fair_p * (1.0 + rng.gauss(0.0, 0.03))))

        if market == "h2h":
            sel = rng.choice([home, "Draw", away] if three else [home, away])
            pt = None
            mlabel = "1N2" if three else "Vainqueur"
            slabel = "Match nul" if sel == "Draw" else f"{sel} gagne"
        else:
            sel = rng.choice(["Over", "Under"])
            pt = 2.5 if three else 220.5
            mlabel = f"Plus/Moins {str(pt).replace('.', ',')}"
            slabel = f"{'Plus' if sel == 'Over' else 'Moins'} de {str(pt).replace('.', ',')}"

        won = rng.random() < close_p
        result = "won" if won else "lost"
        profit = round(odds - 1.0, 4) if won else -1.0
        kfrac = kelly_stake_fraction(fair_p, odds, cfg.staking.kelly_fraction, cfg.staking.max_stake_pct)
        oid = f"demo_hist_{i:04d}"
        tracked[oid] = {
            "id": oid,
            "alerted_at": iso(alerted),
            "event_id": f"ev_hist_{i:04d}",
            "sport_key": sk,
            "sport_group": mk.sport_group(sk),
            "sport_title": st,
            "home": home,
            "away": away,
            "commence_time": iso(commence),
            "market": market,
            "line": "" if pt is None else f"{pt:g}",
            "point": pt,
            "selection": sel,
            "market_label": mlabel,
            "selection_label": slabel,
            "bookmaker": bkey,
            "bookmaker_title": btitle,
            "odds": odds,
            "fair_prob": round(fair_p, 5),
            "ev": round(ev, 5),
            "kelly": round(kfrac, 5),
            "grade": "A" if ev >= 0.045 else "B",
            "closing_fair_prob": round(close_p, 5),
            "closing_at": iso(commence - timedelta(minutes=5)),
            "result": result,
            "profit": profit,
        }
    return tracked

