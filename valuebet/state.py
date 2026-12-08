"""Persistance JSON atomique de l'état (dédoublonnage des alertes, suivi, planificateur)."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


def load_json(path: str | os.PathLike[str], default: Any) -> Any:
    p = Path(path)
    if not p.exists():
        return default
    try:
        with p.open(encoding="utf-8") as fh:
            return json.load(fh)
    except (json.JSONDecodeError, OSError):
        # Fichier corrompu (ex : run interrompu) : on repart proprement plutôt que de planter.
        backup = p.with_suffix(p.suffix + ".corrupt")
        try:
            p.replace(backup)
        except OSError:
            pass
        return default


def save_json(path: str | os.PathLike[str], data: Any, indent: int | None = None) -> None:
    """Écriture atomique (fichier temporaire + rename) pour ne jamais laisser un JSON tronqué."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=f".{p.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=indent, separators=None if indent else (",", ":"))
            fh.write("\n")
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class State:
    """Regroupe les fichiers d'état sous `state_dir`."""

    def __init__(self, state_dir: str | os.PathLike[str]) -> None:
        self.dir = Path(state_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.alerts: dict[str, dict] = load_json(self.dir / "alerts.json", {})
        self.tracked: dict[str, dict] = load_json(self.dir / "tracked.json", {})
        self.scheduler: dict[str, Any] = load_json(self.dir / "scheduler.json", {})
        self.history: list[dict] = load_json(self.dir / "history.json", [])
        self.first_seen: dict[str, str] = load_json(self.dir / "first_seen.json", {})

    def save(self) -> None:
        save_json(self.dir / "alerts.json", self.alerts)
        save_json(self.dir / "tracked.json", self.tracked)
        save_json(self.dir / "scheduler.json", self.scheduler, indent=1)
        save_json(self.dir / "history.json", self.history[-500:])
        save_json(self.dir / "first_seen.json", self.first_seen)
