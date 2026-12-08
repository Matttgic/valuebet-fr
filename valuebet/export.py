"""Export des fichiers JSON consommés par le site statique (`web/data/`)."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from .config import Config
from .models import iso
from .state import save_json


def write_opportunities(
    cfg: Config,
    now: datetime,
    source: str,
    opportunities: list[dict],
    stats: dict,
    bookmakers: list[dict],
    history: list[dict],
    quota: dict,
    errors: list[str] | None = None,
    plan: list[dict] | None = None,
    closest: list[dict] | None = None,
) -> Path:
    """Écrit `web/data/opportunities.json` selon `docs/DATA_CONTRACT.md`."""
    next_scan = now + timedelta(minutes=cfg.scan_interval_min)
    payload = {
        "schema": 1,
        "generated_at": iso(now),
        "source": source,
        "next_scan_at": iso(next_scan),
        "quota": quota,
        "config": cfg.public_dict(),
        "stats": stats,
        "opportunities": opportunities,
        "closest": closest or [],
        "bookmakers": bookmakers,
        "history": history,
        "errors": errors or [],
        "plan": plan or [],
    }
    target = Path(cfg.paths.web_data_dir) / "opportunities.json"
    save_json(target, payload, indent=2)
    return target


def write_performance(cfg: Config, now: datetime, perf_data: dict) -> Path:
    """Écrit `web/data/performance.json` selon `docs/DATA_CONTRACT.md`."""
    perf_data.setdefault("schema", 1)
    perf_data["generated_at"] = iso(now)
    target = Path(cfg.paths.web_data_dir) / "performance.json"
    save_json(target, perf_data, indent=2)
    return target
