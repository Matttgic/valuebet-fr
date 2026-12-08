"""Alertes : Telegram, Discord et ntfy (push gratuit sur téléphone), avec dédoublonnage."""

from __future__ import annotations

import html
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import datetime

from .config import Config
from .models import Opportunity, iso, parse_ts

log = logging.getLogger(__name__)

try:
    from zoneinfo import ZoneInfo

    PARIS = ZoneInfo("Europe/Paris")
except Exception:  # pragma: no cover - tzdata absent
    PARIS = None  # type: ignore[assignment]

SPORT_EMOJI = {"Football": "⚽", "Basket": "🏀", "Tennis": "🎾", "Hockey": "🏒", "Rugby": "🏉", "MMA": "🥊",
               "Boxe": "🥊", "Football US": "🏈", "Baseball": "⚾", "Handball": "🤾"}
DAYS = ["lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim."]

Poster = Callable[[str, bytes, dict[str, str]], int]


def http_post(url: str, body: bytes, headers: dict[str, str]) -> int:
    req = urllib.request.Request(url, data=body, headers={"User-Agent": "valuebet-fr/1.0", **headers}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:  # noqa: S310
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        log.warning("Échec d'envoi d'alerte: %s", e)
        return 0


def fr_num(x: float, digits: int = 2) -> str:
    return f"{x:.{digits}f}".replace(".", ",")


def fr_pct(x: float, digits: int = 1) -> str:
    return f"{'+' if x >= 0 else ''}{fr_num(x * 100, digits)} %"


def fr_time(dt: datetime, now: datetime) -> str:
    local = dt.astimezone(PARIS) if PARIS else dt
    delta = dt - now
    mins = int(delta.total_seconds() // 60)
    rel = f"dans {mins // 60} h {mins % 60:02d}" if mins >= 60 else f"dans {max(mins, 0)} min"
    return f"{DAYS[local.weekday()]} {local:%d/%m %H:%M} ({rel})"


def should_alert(opp: Opportunity, cfg: Config, now: datetime) -> bool:
    a = cfg.alerts
    books = a.books or cfg.strategy.target_books
    return (
        not opp.suspect
        and opp.grade in a.grades
        and opp.ev >= a.min_ev
        and opp.bookmaker in books
        and opp.commence_time > now
        and "stale_target" not in opp.flags
    )


def select_new(opps: list[Opportunity], sent: dict[str, dict], cfg: Config, now: datetime) -> list[Opportunity]:
    """Filtre les opportunités à notifier (nouvelles ou nettement améliorées)."""
    out = []
    for o in opps:
        if not should_alert(o, cfg, now):
            continue
        prev = sent.get(o.id)
        if prev and o.ev < prev["ev"] + cfg.alerts.reping_ev_delta and o.odds < prev["odds"] * 1.03:
            continue
        out.append(o)
    out.sort(key=lambda o: (-o.score, -o.ev))
    return out[: cfg.alerts.max_per_run]


def format_text(o: Opportunity, now: datetime, rich: bool = True) -> str:
    e = html.escape if rich else (lambda s: s)
    b = (lambda s: f"<b>{s}</b>") if rich else (lambda s: s)
    emoji = SPORT_EMOJI.get(o.sport_group, "🎯")
    lines = [
        f"🟢 {b('VALUE ' + fr_pct(o.ev))} · Grade {o.grade}{' · robuste' if o.robust else ''}",
        f"{emoji} {e(o.sport_title)} — {e(o.home)} – {e(o.away)}",
        f"🕒 {fr_time(o.commence_time, now)}",
        f"🎯 {b(e(o.selection_label))} ({e(o.market_label)})",
        f"🏦 {e(o.bookmaker_title)} @ {b(fr_num(o.odds))}  (juste {fr_num(o.fair_odds)})",
    ]
    if o.stake > 0:
        lines.append(f"💶 Mise conseillée : {fr_num(o.stake, 2).rstrip('0').rstrip(',')} € ({fr_num(o.kelly * 100, 1)} % bankroll)")
    return "\n".join(lines)


def send_all(opps: list[Opportunity], cfg: Config, now: datetime, post: Poster = http_post) -> dict[str, int]:
    """Envoie les alertes sur chaque canal configuré. Renvoie le nombre de messages réussis par canal."""
    a = cfg.alerts
    stats = {"telegram": 0, "discord": 0, "ntfy": 0}
    if not opps or not a.enabled:
        return stats
    footer = f"\n\n🔗 {a.site_url}" if a.site_url else ""

    if a.telegram_bot_token and a.telegram_chat_id:
        url = f"https://api.telegram.org/bot{a.telegram_bot_token}/sendMessage"
        # Regroupe par paquets pour limiter le nombre de messages (limite Telegram : 4096 caractères).
        chunk: list[str] = []
        chunks: list[str] = []
        for o in opps:
            t = format_text(o, now, rich=True)
            if sum(len(c) for c in chunk) + len(t) > 3500:
                chunks.append("\n\n".join(chunk))
                chunk = []
            chunk.append(t)
        if chunk:
            chunks.append("\n\n".join(chunk))
        for text in chunks:
            body = urllib.parse.urlencode({
                "chat_id": a.telegram_chat_id, "text": text + footer, "parse_mode": "HTML",
                "disable_web_page_preview": "true",
            }).encode()
            if post(url, body, {"Content-Type": "application/x-www-form-urlencoded"}) == 200:
                stats["telegram"] += 1

    if a.discord_webhook_url:
        for i in range(0, len(opps), 10):
            text = "\n\n".join(format_text(o, now, rich=False) for o in opps[i:i + 10])[:1900]
            body = json.dumps({"content": text + footer, "username": "ValueBet FR"}).encode()
            if post(a.discord_webhook_url, body, {"Content-Type": "application/json"}) in (200, 204):
                stats["discord"] += 1

    if a.ntfy_topic:
        topic = a.ntfy_topic if a.ntfy_topic.startswith("http") else f"https://ntfy.sh/{a.ntfy_topic}"
        for o in opps:
            title = f"Value {fr_pct(o.ev)} - {o.bookmaker_title} @ {fr_num(o.odds)}"
            headers = {"Title": title.encode("ascii", "ignore").decode(), "Priority": "high" if o.grade == "A" else "default",
                       "Tags": "moneybag"}
            if a.site_url:
                headers["Click"] = a.site_url
            if post(topic, format_text(o, now, rich=False).encode("utf-8"), headers) == 200:
                stats["ntfy"] += 1
    return stats


def mark_sent(sent: dict[str, dict], opps: list[Opportunity], now: datetime) -> None:
    for o in opps:
        sent[o.id] = {"ev": o.ev, "odds": o.odds, "ts": iso(now), "start": iso(o.commence_time)}


def prune_sent(sent: dict[str, dict], now: datetime) -> None:
    for k in [k for k, v in sent.items() if (parse_ts(v.get("start")) or now) < now]:
        del sent[k]


def channels_configured(cfg: Config) -> list[str]:
    a = cfg.alerts
    out = []
    if a.telegram_bot_token and a.telegram_chat_id:
        out.append("telegram")
    if a.discord_webhook_url:
        out.append("discord")
    if a.ntfy_topic:
        out.append("ntfy")
    return out
