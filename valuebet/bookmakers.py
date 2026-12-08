"""Annuaire des bookmakers : opérateurs agréés ANJ (cibles) et références « sharp »."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Bookmaker:
    key: str
    title: str
    url: str
    role: str  # "target" (jouable en France, agréé ANJ) | "reference" (sharp, sert à estimer la cote juste)
    color: str
    note: str = ""


# Clés de The Odds API (https://the-odds-api.com/sports-odds-data/bookmaker-apis.html).
# Les 5 opérateurs ANJ couverts par l'API au moment de la rédaction. Les autres sites agréés
# (ParionsSport, ZEbet, Bwin, Vbet, Bet365.fr, PokerStars…) ne sont pas fournis par l'API.
BOOKMAKERS: dict[str, Bookmaker] = {
    "parionssport_fr": Bookmaker(
        "parionssport_fr",
        "Parions Sport",
        "https://www.pointdevente.parionssport.fdj.fr/paris-ouverts",
        "target",
        "#0ea5e9",
        "FDJ Parions Sport Point de Vente : offre publique officielle SQLite, aucune limitation de compte en point de vente.",
    ),
    "winamax_fr": Bookmaker("winamax_fr", "Winamax", "https://www.winamax.fr/paris-sportifs", "target", "#e3001b"),
    "betclic_fr": Bookmaker("betclic_fr", "Betclic", "https://www.betclic.fr/", "target", "#e4002b"),
    "unibet_fr": Bookmaker(
        "unibet_fr", "Unibet", "https://www.unibet.fr/paris-football", "target", "#14805e", "Collecte directe SSR ou API"
    ),
    "pmu_fr": Bookmaker("pmu_fr", "PMU Sport", "https://paris-sportifs.pmu.fr/", "target", "#0a8a3c"),
    "netbet_fr": Bookmaker(
        "netbet_fr", "NetBet", "https://www.netbet.fr/", "target", "#ff6a00", "Collecte directe SSR ou API"
    ),
    "pinnacle": Bookmaker(
        "pinnacle",
        "Pinnacle",
        "https://www.pinnacle.com/",
        "reference",
        "#f2a900",
        "Bookmaker « sharp » à faible marge, accepte les gagnants : meilleure estimation de la vraie probabilité. "
        "Non accessible en France, utilisé uniquement comme référence.",
    ),
    "betfair_ex_eu": Bookmaker(
        "betfair_ex_eu",
        "Betfair Exchange",
        "https://www.betfair.com/exchange/",
        "reference",
        "#ffb80c",
        "Bourse de paris : prix formés par les parieurs, référence secondaire.",
    ),
    "matchbook": Bookmaker("matchbook", "Matchbook", "https://www.matchbook.com/", "reference", "#1b75bb"),
}


def get(key: str, title: str | None = None) -> Bookmaker:
    """Retourne la fiche du bookmaker (fiche générique si inconnu)."""
    if key in BOOKMAKERS:
        return BOOKMAKERS[key]
    return Bookmaker(key, title or key, "", "other", "#888888")


def bookmakers_param(keys: list[str]) -> str:
    return ",".join(dict.fromkeys(keys))
