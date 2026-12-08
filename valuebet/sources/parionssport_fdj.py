"""Collecteur officiel public FDJ Parions Sport Point de Vente (SQLite ZIP).

Source publique officielle FDJ :
  https://www.pointdevente.parionssport.fdj.fr/service-sport-pointdevente-bff/v1/files/spdv_mobile_offre.sqlite.zip

Ne contourne aucun anti-bot ni CAPTCHA : lit directement la base d'offre publique diffusée par la FDJ
pour préparer ses bulletins (jouables en point de vente FDJ sans limitation de compte).
Extrait : 1/N/2 (h2h), Face à Face (h2h 2 issues), Plus/Moins (totals) et Face à Face H Match (spreads).
"""

from __future__ import annotations

import io
import logging
import re
import sqlite3
import tempfile
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from datetime import datetime, timezone

from ..models import BookMarket, Outcome, utcnow
from .matcher import RawBookEvent

log = logging.getLogger(__name__)

OFFER_ZIP_URL = (
    "https://www.pointdevente.parionssport.fdj.fr/service-sport-pointdevente-bff/v1/files/spdv_mobile_offre.sqlite.zip"
)
Transport = Callable[[str, float], tuple[int, bytes]]

SPORT_MAP: dict[int, str] = {
    100: "soccer",
    600: "tennis",
    601600: "basketball",
    964500: "rugbyunion",
    1100: "handball",
    2100: "icehockey",
    700: "americanfootball",
    364800: "boxing",
    2115551: "mma",
}

TOTAL_LINE_RE = re.compile(r"^(Plus|Moins)\s+([0-9]+(?:[.,][0-9]+)?)$", re.IGNORECASE)
SPREAD_RE = re.compile(r"^(.+?)\s*\[\s*([+-]?[0-9]+(?:[.,][0-9]+)?)\s*\]$")


def urllib_transport(url: str, timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": "valuebet-fr/1.0", "Accept": "*/*"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read() or b""


def _split_match(label: str) -> tuple[str, str] | None:
    """Sépare « Aston Villa-Paris SG » ou « A - B » en (home, away)."""
    if " - " in label:
        a, b = label.split(" - ", 1)
        return a.strip(), b.strip()
    # Attention aux noms composés (Saint-Etienne, Bodø/Glimt) : on sépare sur le tiret central si 1 seul tiret
    parts = label.split("-")
    if len(parts) == 2:
        return parts[0].strip(), parts[1].strip()
    return None


def parse_sqlite_bytes(db_bytes: bytes, now: datetime | None = None) -> list[RawBookEvent]:
    """Parse la base SQLite FDJ en liste de `RawBookEvent`."""
    now = now or utcnow()
    with tempfile.NamedTemporaryFile(suffix=".sqlite") as tf:
        tf.write(db_bytes)
        tf.flush()
        con = sqlite3.connect(tf.name)
        try:
            row = con.execute("SELECT created_ts FROM info LIMIT 1").fetchone()
            created_ts = (
                datetime.fromtimestamp(int(row[0]), tz=timezone.utc)
                if row and row[0]
                else now
            )
            # Récupère les événements ouverts sur les sports supportés
            sport_ids = tuple(SPORT_MAP.keys())
            placeholders = ",".join("?" for _ in sport_ids)
            ev_rows = con.execute(
                f"""
                SELECT o.event_id, o.start_ts, o.match, c.comp, c.sport_ref
                FROM offer_1n2 o
                JOIN comp c ON c.comp_id = o.comp_ref
                WHERE c.sport_ref IN ({placeholders})
                  AND o.start_ts IS NOT NULL
                """,
                sport_ids,
            ).fetchall()

            events_meta: dict[int, tuple[str, str, datetime, str, str]] = {}
            for eid, start_ts, match_lbl, comp_name, sref in ev_rows:
                if not match_lbl:
                    continue
                pair = _split_match(str(match_lbl))
                if not pair:
                    continue
                start_dt = datetime.fromtimestamp(int(start_ts), tz=timezone.utc)
                events_meta[int(eid)] = (SPORT_MAP[int(sref)], str(comp_name or ""), start_dt, pair[0], pair[1])

            if not events_meta:
                return []

            # Charge les marchés principaux : 1 = 1/N/2, 20 = Face à Face, 7 = Plus/Moins, 66 = Face à Face H Match
            mkt_rows = con.execute(
                """
                SELECT m.event_id, m.market_id, m.pari_type_ref, m.lib, m.handicap, b.lib, b.team, b.cote
                FROM market m
                JOIN buttons b ON b.market_id = m.market_id
                WHERE m.pari_type_ref IN (1, 20, 7, 66)
                  AND m.status_ref = 1
                  AND b.cote IS NOT NULL AND b.cote > 1.0
                """
            ).fetchall()
        finally:
            con.close()

    by_ev_mkt: dict[tuple[int, int], tuple[int, str, str | None, list[tuple[str, str, float]]]] = {}
    for eid, mid, pt, mlib, hcap, blib, bteam, cote in mkt_rows:
        if int(eid) not in events_meta:
            continue
        entry = by_ev_mkt.setdefault((int(eid), int(mid)), (int(pt), str(mlib or ""), hcap, []))
        entry[3].append((str(blib or ""), str(bteam or ""), float(cote)))

    per_event: dict[int, dict[str, list[Outcome]]] = {}
    for (eid, _mid), (pt, mlib, hcap, btns) in by_ev_mkt.items():
        sg, _, _, home, away = events_meta[eid]
        # Si les boutons donnent les vrais noms d'équipes (utile quand le nom a un tiret composé), on garde home/away
        if pt == 1 and len(btns) == 3:
            # 1/N/2
            ocs = []
            for blib, _, cote in btns:
                if blib == "1":
                    ocs.append(Outcome(home, cote))
                elif blib.upper() == "N":
                    ocs.append(Outcome("Draw", cote))
                elif blib == "2":
                    ocs.append(Outcome(away, cote))
            if len(ocs) == 3:
                per_event.setdefault(eid, {}).setdefault("h2h", []).extend(ocs)

        elif pt == 20 and len(btns) == 2:
            # Face à Face (2 issues : tennis, NBA, rugby, boxe, NFL…). On évite de remplacer un 1N2 football !
            if sg == "soccer":
                continue
            ocs = []
            for blib, _, cote in btns:
                if blib == "1":
                    ocs.append(Outcome(home, cote))
                elif blib == "2":
                    ocs.append(Outcome(away, cote))
            if len(ocs) == 2 and "h2h" not in per_event.get(eid, {}):
                per_event.setdefault(eid, {}).setdefault("h2h", []).extend(ocs)

        elif pt == 7 and len(btns) == 2:
            # Plus/Moins MATCH ENTIER uniquement (exclut les totaux d'équipe « Plus/Moins FC Porto » !)
            if mlib.strip().lower() != "plus/moins":
                continue
            h_txt = (hcap or "").lower()
            if any(x in h_txt for x in ("mt", "mi-temps", "période", "quart", "set", "équipe")):
                continue
            # En hockey/basketball, Pinnacle inclut les prolongations : ne jamais comparer un total « Temps Réglementaire »
            if sg in ("icehockey", "basketball") and "temps réglementaire" in h_txt:
                continue
            ocs = []
            for blib, _, cote in btns:
                m = TOTAL_LINE_RE.match(blib.strip())
                if not m:
                    continue
                side = "Over" if m.group(1).lower() == "plus" else "Under"
                val = float(m.group(2).replace(",", "."))
                ocs.append(Outcome(side, cote, val))
            if len(ocs) == 2 and ocs[0].point == ocs[1].point and ocs[0].name != ocs[1].name:
                per_event.setdefault(eid, {}).setdefault("totals", []).extend(ocs)

        elif pt == 66 and len(btns) == 2:
            # Face à Face Handicap points (ex. Basketball "Joventut [+3,5]" / "Valence [-3,5]")
            ocs = []
            for blib, _, cote in btns:
                m = SPREAD_RE.match(blib.strip())
                if not m:
                    continue
                team_lbl = m.group(1).strip()
                pt_val = float(m.group(2).replace(",", "."))
                # Associe au home ou away par correspondance de nom
                if team_lbl.lower() == home.lower() or home.lower() in team_lbl.lower():
                    ocs.append(Outcome(home, cote, pt_val))
                elif team_lbl.lower() == away.lower() or away.lower() in team_lbl.lower():
                    ocs.append(Outcome(away, cote, pt_val))
            if len(ocs) == 2 and ocs[0].name != ocs[1].name and abs((ocs[0].point or 0) + (ocs[1].point or 0)) < 1e-6:
                per_event.setdefault(eid, {}).setdefault("spreads", []).extend(ocs)

    out: list[RawBookEvent] = []
    for eid, mkts in per_event.items():
        sg, comp, start_dt, home, away = events_meta[eid]
        book_mkts = {k: BookMarket(k, v, created_ts) for k, v in mkts.items() if len(v) >= 2}
        if not book_mkts:
            continue
        out.append(
            RawBookEvent(
                sport_group=sg,
                league=comp,
                commence_time=start_dt,
                home=home,
                away=away,
                book_key="parionssport_fr",
                book_title="Parions Sport",
                markets=book_mkts,
                last_update=created_ts,
            )
        )
    return out


def fetch(
    url: str = OFFER_ZIP_URL,
    timeout: float = 20.0,
    transport: Transport = urllib_transport,
    now: datetime | None = None,
) -> tuple[list[RawBookEvent], list[str]]:
    """Télécharge le ZIP officiel FDJ et extrait tous les événements ouverts."""
    try:
        status, body = transport(url, timeout)
        if status != 200 or not body:
            return [], [f"parionssport_fr: HTTP {status}"]
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            db_name = next((n for n in zf.namelist() if n.endswith(".sqlite")), zf.namelist()[0])
            db_bytes = zf.read(db_name)
        events = parse_sqlite_bytes(db_bytes, now=now)
        log.info("Parions Sport (FDJ) : %d événements extraits", len(events))
        return events, []
    except Exception as exc:
        return [], [f"parionssport_fr: {exc}"]
