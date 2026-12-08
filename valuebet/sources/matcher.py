"""Appariement strict (cross-bookmaker) entre événements Pinnacle et bookmakers français ANJ.

En collecte directe sans agrégateur tiers, chaque bookmaker nomme les équipes différemment
(ex. « Paris Saint Germain » vs « Paris SG » vs « PSG », « Bayern Munich » vs « Bayern München »).
Un faux appariement créerait de fausses value bets catastrophiques : on applique donc des règles
conservatrices :
  1. Même catégorie de sport obligatoire.
  2. Écart de coup d'envoi ≤ 90 minutes.
  3. Garde stricte sur les qualificateurs (Femmes/W, U19/U20/U21/U23, B/II/Reserves, Esports) :
     si un côté a un qualificateur et l'autre non → rejet immédiat.
  4. Normalisation bilingue FR/EN + table d'alias clubs/pays/NBA/NHL + appariement tennis (nom + initiale).
  5. Double validation : les DEUX participants doivent dépasser le seuil de similarité.
  6. Contrôle anti-inversion/erreur grossière sur les favoris (si disponibles).
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..models import BookMarket, BookOdds, Event, Outcome

MAX_TIME_DIFF = timedelta(minutes=90)

# Qualificateurs critiques : ne JAMAIS apparier une équipe senior masculine avec une réserve / U21 / féminine.
QUALIFIER_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("women", re.compile(r"\b(women|woman|femmes|feminin|feminine|ladies|femenino|frauen|w|f)\b|\(w\)|\(f\)")),
    ("u17", re.compile(r"\bu\s?17\b")),
    ("u18", re.compile(r"\bu\s?18\b")),
    ("u19", re.compile(r"\bu\s?19\b")),
    ("u20", re.compile(r"\bu\s?20\b")),
    ("u21", re.compile(r"\bu\s?21\b")),
    ("u23", re.compile(r"\bu\s?23\b")),
    ("reserve", re.compile(r"\b(ii|b|reserves|reserve|jong|castilla|youth)\b")),
    ("esport", re.compile(r"\b(esports|esport|cyber|simulated|srl)\b")),
]

# Alias bilingues FR ↔ EN (clé normalisée → forme canonique)
TEAM_ALIASES: dict[str, str] = {
    # France
    "psg": "paris saint germain",
    "paris sg": "paris saint germain",
    "paris saint-germain": "paris saint germain",
    "om": "olympique marseille",
    "marseille": "olympique marseille",
    "ol": "olympique lyon",
    "lyon": "olympique lyon",
    "olympique lyonnais": "olympique lyon",
    "losc": "lille",
    "losc lille": "lille",
    "rc lens": "lens",
    "as monaco": "monaco",
    "ogc nice": "nice",
    "stade rennais": "rennes",
    "stade brestois": "brest",
    "stade de reims": "reims",
    "rc strasbourg": "strasbourg",
    "strasbourg alsace": "strasbourg",
    "fc nantes": "nantes",
    "toulouse fc": "toulouse",
    "aj auxerre": "auxerre",
    "angers sco": "angers",
    "le havre ac": "le havre",
    "as saint etienne": "saint etienne",
    "saint-etienne": "saint etienne",
    "montpellier hsc": "montpellier",
    # Angleterre
    "man city": "manchester city",
    "man united": "manchester united",
    "man utd": "manchester united",
    "tottenham": "tottenham hotspur",
    "spurs": "tottenham hotspur",
    "newcastle": "newcastle united",
    "west ham": "west ham united",
    "wolves": "wolverhampton wanderers",
    "wolverhampton": "wolverhampton wanderers",
    "brighton": "brighton hove albion",
    "brighton and hove albion": "brighton hove albion",
    "nottingham": "nottingham forest",
    "nottm forest": "nottingham forest",
    "west brom": "west bromwich albion",
    "west bromwich": "west bromwich albion",
    "sheffield utd": "sheffield united",
    "sheffield wed": "sheffield wednesday",
    "leicester": "leicester city",
    "ipswich": "ipswich town",
    "leeds": "leeds united",
    "qpr": "queens park rangers",
    "crystal palace": "crystal palace",
    # Espagne
    "fc barcelone": "barcelona",
    "barcelone": "barcelona",
    "real madrid": "real madrid",
    "atl madrid": "atletico madrid",
    "atletico de madrid": "atletico madrid",
    "athletic bilbao": "athletic club",
    "betis seville": "real betis",
    "betis": "real betis",
    "seville": "sevilla",
    "fc seville": "sevilla",
    "valence": "valencia",
    "real sociedad": "real sociedad",
    "celta vigo": "celta de vigo",
    "majorque": "mallorca",
    "gerone": "girona",
    "espanyol barcelone": "espanyol",
    # Italie
    "inter milan": "inter",
    "inter milano": "inter",
    "internazionale": "inter",
    "ac milan": "milan",
    "milan ac": "milan",
    "as rome": "roma",
    "as roma": "roma",
    "lazio rome": "lazio",
    "naples": "napoli",
    "juventus turin": "juventus",
    "atalanta bergame": "atalanta",
    "bologne": "bologna",
    "fiorentina": "fiorentina",
    "genoa": "genoa",
    "genes": "genoa",
    "torino": "torino",
    "parme": "parma",
    "modene": "modena",
    "venise": "venezia",
    "verone": "hellas verona",
    "come": "como",
    "como 1907": "como",
    "ac pisa 1909": "pisa",
    "pise": "pisa",
    # Allemagne
    "bayern munich": "bayern munchen",
    "bayern": "bayern munchen",
    "dortmund": "borussia dortmund",
    "bvb dortmund": "borussia dortmund",
    "leverkusen": "bayer leverkusen",
    "rb leipzig": "leipzig",
    "eintracht francfort": "eintracht frankfurt",
    "francfort": "eintracht frankfurt",
    "fribourg": "freiburg",
    "mayence": "mainz",
    "stuttgart": "vfb stuttgart",
    "wolfsbourg": "wolfsburg",
    "werder breme": "werder bremen",
    "augsbourg": "augsburg",
    "hambourg": "hamburger",
    "hamburger sv": "hamburger",
    "monchengladbach": "borussia monchengladbach",
    "m gladbach": "borussia monchengladbach",
    "fc cologne": "koln",
    "cologne": "koln",
    # Europe / LDC
    "club bruges": "club brugge",
    "bruges": "club brugge",
    "copenhague": "copenhagen",
    "fc copenhague": "copenhagen",
    "etoile rouge": "red star belgrade",
    "crvena zvezda": "red star belgrade",
    "benfica lisbonne": "benfica",
    "sporting portugal": "sporting cp",
    "sporting lisbonne": "sporting cp",
    "sporting": "sporting cp",
    "fc porto": "porto",
    "psv eindhoven": "psv",
    "ajax amsterdam": "ajax",
    "feyenoord rotterdam": "feyenoord",
    "aek athenes": "aek athens",
    "olympiakos": "olympiacos",
    "panathinaikos": "panathinaikos",
    "slavia prague": "slavia praha",
    "sparta prague": "sparta praha",
    "viktoria plzen": "plzen",
    "salzbourg": "salzburg",
    "rb salzbourg": "salzburg",
    "lask linz": "lask",
    "bodo glimt": "bodo glimt",
    "shakhtar donetsk": "shakhtar",
    "dynamo kiev": "dynamo kyiv",
    "celtic glasgow": "celtic",
    "glasgow rangers": "rangers",
    "young boys berne": "young boys",
    "servette geneve": "servette",
    "fc bale": "basel",
    "anderlecht": "anderlecht",
    "union saint gilloise": "union sg",
    # NBA, NHL & NFL (abréviations Unibet / FDJ → noms complets Pinnacle / ESPN)
    "atl hawks": "atlanta hawks",
    "bos celtics": "boston celtics",
    "bkn nets": "brooklyn nets",
    "cha hornets": "charlotte hornets",
    "chi bulls": "chicago bulls",
    "cle cavaliers": "cleveland cavaliers",
    "dal mavericks": "dallas mavericks",
    "den nuggets": "denver nuggets",
    "det pistons": "detroit pistons",
    "gs warriors": "golden state warriors",
    "hou rockets": "houston rockets",
    "ind pacers": "indiana pacers",
    "la clippers": "los angeles clippers",
    "la lakers": "los angeles lakers",
    "mem grizzlies": "memphis grizzlies",
    "mia heat": "miami heat",
    "mil bucks": "milwaukee bucks",
    "min timberwolves": "minnesota timberwolves",
    "no pelicans": "new orleans pelicans",
    "ny knicks": "new york knicks",
    "okc thunder": "oklahoma city thunder",
    "orl magic": "orlando magic",
    "phi 76ers": "philadelphia 76ers",
    "phila 76ers": "philadelphia 76ers",
    "phx suns": "phoenix suns",
    "por trail blazers": "portland trail blazers",
    "sa spurs": "san antonio spurs",
    "sac kings": "sacramento kings",
    "tor raptors": "toronto raptors",
    "uta jazz": "utah jazz",
    "was wizards": "washington wizards",
    # NHL
    "ana ducks": "anaheim ducks",
    "bos bruins": "boston bruins",
    "buf sabres": "buffalo sabres",
    "car hurricanes": "carolina hurricanes",
    "cbj blue jackets": "columbus blue jackets",
    "cgy flames": "calgary flames",
    "chi blackhawks": "chicago blackhawks",
    "col avalanche": "colorado avalanche",
    "dal stars": "dallas stars",
    "det red wings": "detroit red wings",
    "edm oilers": "edmonton oilers",
    "fla panthers": "florida panthers",
    "la kings": "los angeles kings",
    "min wild": "minnesota wild",
    "mon canadiens": "montreal canadiens",
    "mtl canadiens": "montreal canadiens",
    "nj devils": "new jersey devils",
    "nsh predators": "nashville predators",
    "ny islanders": "new york islanders",
    "ny rangers": "new york rangers",
    "ott senators": "ottawa senators",
    "phi flyers": "philadelphia flyers",
    "pit penguins": "pittsburgh penguins",
    "sea kraken": "seattle kraken",
    "sj sharks": "san jose sharks",
    "stl blues": "st louis blues",
    "tb lightning": "tampa bay lightning",
    "tor maple leafs": "toronto maple leafs",
    "van canucks": "vancouver canucks",
    "vgk golden knights": "vegas golden knights",
    "was capitals": "washington capitals",
    "win jets": "winnipeg jets",
    "wpg jets": "winnipeg jets",
    # NFL
    "bal ravens": "baltimore ravens",
    "tb buccaneers": "tampa bay buccaneers",
    "kc chiefs": "kansas city chiefs",
    "sf 49ers": "san francisco 49ers",
    "gb packers": "green bay packers",
    "ne patriots": "new england patriots",
    "no saints": "new orleans saints",
    "ny giants": "new york giants",
    "ny jets": "new york jets",
    "la rams": "los angeles rams",
    "la chargers": "los angeles chargers",
    "lv raiders": "las vegas raiders",
    # Pays (FR → EN)
    "allemagne": "germany",
    "angleterre": "england",
    "espagne": "spain",
    "italie": "italy",
    "belgique": "belgium",
    "pays bas": "netherlands",
    "suisse": "switzerland",
    "autriche": "austria",
    "pologne": "poland",
    "turquie": "turkey",
    "grece": "greece",
    "ecosse": "scotland",
    "irlande": "ireland",
    "pays de galles": "wales",
    "suede": "sweden",
    "norvege": "norway",
    "danemark": "denmark",
    "croatie": "croatia",
    "serbie": "serbia",
    "republique tcheque": "czech republic",
    "tchequie": "czech republic",
    "etats unis": "united states",
    "bresil": "brazil",
    "argentine": "argentina",
    "maroc": "morocco",
    "algerie": "algeria",
    "tunisie": "tunisia",
    "japon": "japan",
    "coree du sud": "south korea",
    "australie": "australia",
}

NOISE_TOKENS = {
    "fc", "cf", "sc", "ac", "as", "ss", "us", "rc", "fk", "sk", "bk", "nk", "ik", "if",
    "sv", "bv", "vfb", "vfl", "tsg", "tsv", "bsc", "ssc", "afc", "cfc", "sl", "cd", "ud",
    "sd", "rcd", "ca", "ogc", "aj", "stade", "olympique", "sporting", "club", "calcio",
    "1909", "1907", "1904", "1899", "04", "05", "96", "de", "du", "la", "le", "les",
}


def strip_accents(text: str) -> str:
    # Gère aussi ø, ł, ß
    text = text.replace("ø", "o").replace("Ø", "O").replace("ß", "ss").replace("ł", "l").replace("Ł", "L")
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def qualifiers(name: str) -> frozenset[str]:
    low = strip_accents(name).lower()
    return frozenset(tag for tag, pat in QUALIFIER_PATTERNS if pat.search(low))


def normalize_team(name: str) -> str:
    s = strip_accents(name).lower()
    s = re.sub(r"[./'’\-_,()]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if s in TEAM_ALIASES:
        return TEAM_ALIASES[s]
    # Retire tokens de bruit courants en préfixe/suffixe puis re-vérifie l'alias
    toks = [t for t in s.split() if t not in NOISE_TOKENS]
    cleaned = " ".join(toks) if toks else s
    if cleaned in TEAM_ALIASES:
        return TEAM_ALIASES[cleaned]
    return cleaned


def _tennis_match(a: str, b: str) -> float:
    """Apparie « C. Alcaraz » / « Alcaraz C. » avec « Carlos Alcaraz »."""
    ta = [t for t in re.split(r"[\s.,-]+", strip_accents(a).lower()) if t]
    tb = [t for t in re.split(r"[\s.,-]+", strip_accents(b).lower()) if t]
    if not ta or not tb:
        return 0.0
    if ta == tb:
        return 1.0
    # Nom de famille (token le plus long ou dernier token)
    la, lb = max(ta, key=len), max(tb, key=len)
    if len(la) < 3 or len(lb) < 3:
        return 0.0
    last_sim = difflib.SequenceMatcher(None, la, lb).ratio()
    if last_sim < 0.88:
        return 0.0
    # Vérifie que l'initiale du prénom concorde si disponible des deux côtés
    ia = next((t[0] for t in ta if t != la), None)
    ib = next((t[0] for t in tb if t != lb), None)
    if ia and ib and ia != ib:
        return 0.0
    return 0.94 if last_sim > 0.95 else 0.88


def team_similarity(raw_a: str, raw_b: str, sport_group: str = "") -> float:
    """Score de similarité dans [0, 1] ; 0 immédiat si les qualificateurs (U21, W, B…) divergent."""
    if qualifiers(raw_a) != qualifiers(raw_b):
        return 0.0
    if sport_group == "tennis":
        tscore = _tennis_match(raw_a, raw_b)
        if tscore >= 0.85:
            return tscore
    na, nb = normalize_team(raw_a), normalize_team(raw_b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    sa, sb = set(na.split()), set(nb.split())
    # Sous-ensemble exact de tokens significatifs (ex. "atalanta" vs "atalanta bc", "inter" vs "inter milan")
    if sa and sb and (sa <= sb or sb <= sa):
        overlap = min(len(sa), len(sb)) / max(len(sa), len(sb))
        longer = max(na, nb, key=len)
        shorter = min(na, nb, key=len)
        if len(shorter) >= 4 and (overlap >= 0.5 or shorter in longer):
            return 0.90
    return difflib.SequenceMatcher(None, na, nb).ratio()


@dataclass
class RawBookEvent:
    """Événement tel que retourné par un bookmaker cible avant appariement sur la référence."""

    sport_group: str  # soccer | basketball | tennis | icehockey | rugbyunion | handball | americanfootball | boxing | mma
    league: str
    commence_time: datetime
    home: str
    away: str
    book_key: str
    book_title: str
    markets: dict[str, BookMarket]
    last_update: datetime


def _remap_market(market: BookMarket, src_home: str, src_away: str, ref_home: str, ref_away: str,
                  swapped: bool) -> BookMarket:
    """Aligne les noms d'issues d'un marché cible sur les noms canoniques de l'événement référence."""
    mapped: list[Outcome] = []
    for oc in market.outcomes:
        if market.key == "totals":
            mapped.append(oc)
            continue
        if oc.name == "Draw":
            mapped.append(oc)
            continue
        if oc.name == src_home:
            target_name = ref_away if swapped else ref_home
        elif oc.name == src_away:
            target_name = ref_home if swapped else ref_away
        else:
            continue
        mapped.append(Outcome(target_name, oc.price, oc.point))
    return BookMarket(market.key, mapped, market.last_update)


def _odds_plausible(ref_ev: Event, tgt_markets: dict[str, BookMarket]) -> bool:
    """Garde anti-inversion : rejette si le grand favori Pinnacle (<1.40) est coté >2.50 côté cible."""
    ref_book = next(iter(ref_ev.books.values()), None)
    if not ref_book or "h2h" not in ref_book.markets or "h2h" not in tgt_markets:
        return True
    ref_p = {o.name: o.price for o in ref_book.markets["h2h"].outcomes}
    tgt_p = {o.name: o.price for o in tgt_markets["h2h"].outcomes}
    for name, rp in ref_p.items():
        tp = tgt_p.get(name)
        if tp and ((rp < 1.40 and tp > 2.40) or (tp < 1.40 and rp > 2.40)):
            return False
    return True


def merge_into_reference(ref_events: list[Event], raw_targets: list[RawBookEvent],
                         min_sim: float = 0.80) -> tuple[list[Event], dict[str, int]]:
    """Apparie chaque `RawBookEvent` au meilleur événement référence et attache ses cotes.

    Renvoie (ref_events enrichis, statistiques d'appariement par bookmaker).
    """
    by_sport: dict[str, list[Event]] = {}
    for ev in ref_events:
        sg = ev.sport_key.split("_", 1)[0]
        by_sport.setdefault(sg, []).append(ev)

    stats: dict[str, int] = {}
    for raw in raw_targets:
        cands = by_sport.get(raw.sport_group, [])
        if not cands:
            continue
        best: tuple[float, Event, bool] | None = None
        for ref in cands:
            if abs(ref.commence_time - raw.commence_time) > MAX_TIME_DIFF:
                continue
            s_same = min(
                team_similarity(ref.home, raw.home, raw.sport_group),
                team_similarity(ref.away, raw.away, raw.sport_group),
            )
            s_swap = min(
                team_similarity(ref.home, raw.away, raw.sport_group),
                team_similarity(ref.away, raw.home, raw.sport_group),
            )
            if s_same >= s_swap and s_same >= min_sim:
                cand = (s_same, ref, False)
            elif s_swap > s_same and s_swap >= max(min_sim, 0.88):
                cand = (s_swap, ref, True)
            else:
                continue
            if best is None or cand[0] > best[0]:
                best = cand

        if best is None:
            continue
        _, ref_ev, swapped = best
        remapped = {
            mk: _remap_market(bm, raw.home, raw.away, ref_ev.home, ref_ev.away, swapped)
            for mk, bm in raw.markets.items()
        }
        remapped = {mk: bm for mk, bm in remapped.items() if len(bm.outcomes) >= 2}
        if not remapped or not _odds_plausible(ref_ev, remapped):
            continue
        book = ref_ev.books.setdefault(raw.book_key, BookOdds(raw.book_key, raw.book_title, raw.last_update))
        book.last_update = raw.last_update
        for mk, bm in remapped.items():
            # Si le bookmaker fournit déjà ce marché, on fusionne (utile si plusieurs pages)
            if mk in book.markets and mk != "h2h":
                existing = {(o.name, o.point): o for o in book.markets[mk].outcomes}
                for o in bm.outcomes:
                    existing[(o.name, o.point)] = o
                book.markets[mk] = BookMarket(mk, list(existing.values()), raw.last_update)
            else:
                book.markets[mk] = bm
        stats[raw.book_key] = stats.get(raw.book_key, 0) + 1

    return ref_events, stats
