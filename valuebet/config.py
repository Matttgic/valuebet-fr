"""Configuration : fichier TOML (config.toml) + variables d'environnement pour les secrets."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

DEFAULT_SPORTS = [
    "soccer_france_ligue_one",
    "soccer_france_ligue_two",
    "soccer_epl",
    "soccer_spain_la_liga",
    "soccer_italy_serie_a",
    "soccer_germany_bundesliga",
    "soccer_uefa_champs_league",
    "soccer_uefa_europa_league",
    "basketball_nba",
    "basketball_euroleague",
    "tennis_atp_*",
    "tennis_wta_*",
    "icehockey_nhl",
    "rugbyunion_*",
]


@dataclass
class StrategyConfig:
    min_ev: float = 0.02  # EV minimale pour être listée (2 %)
    max_ev: float = 0.25  # au-delà : « suspect » (erreur de cote probable, cote périmée…)
    min_odds: float = 1.30
    max_odds: float = 8.00
    devig: str = "power"
    require_robust: bool = False  # exiger EV > 0 sous toutes les méthodes pour lister
    max_ref_margin: float = 0.07  # marge max de la référence (au-delà, la référence est trop floue)
    max_ref_age_min: float = 30.0  # référence plus vieille → ignorée
    max_target_age_min: float = 30.0  # cote du bookmaker FR plus vieille → flag stale
    min_minutes_before_start: float = 2.0
    max_hours_ahead: float = 72.0
    reference_books: list[str] = field(default_factory=lambda: ["pinnacle", "betfair_ex_eu"])
    reference_weights: dict[str, float] = field(default_factory=lambda: {"pinnacle": 1.0, "betfair_ex_eu": 0.5})
    target_books: list[str] = field(
        default_factory=lambda: [
            "parionssport_fr", "betclic_fr", "netbet_fr", "winamax_fr", "unibet_fr", "pmu_fr"
        ]
    )
    # Seuil d'EV plus exigeant si la référence n'est pas Pinnacle (moins fiable).
    secondary_ref_min_ev: float = 0.035


@dataclass
class StakingConfig:
    bankroll: float = 1000.0
    kelly_fraction: float = 0.25
    max_stake_pct: float = 0.02
    min_stake: float = 1.0
    round_to: float = 0.5


@dataclass
class ApiConfig:
    api_key: str = ""
    base_url: str = "https://api.the-odds-api.com"
    markets: list[str] = field(default_factory=lambda: ["h2h"])
    # Marchés supplémentaires par préfixe de sport (coûtent 1 crédit de plus chacun).
    extra_markets: dict[str, list[str]] = field(default_factory=dict)
    sports: list[str] = field(default_factory=lambda: list(DEFAULT_SPORTS))
    monthly_quota: int = 500  # offre gratuite
    quota_reset_day: int = 1
    reserve_pct: float = 0.05  # crédits gardés en réserve
    timeout_s: float = 20.0
    max_sports_per_run: int = 12


@dataclass
class AlertConfig:
    enabled: bool = True
    min_ev: float = 0.03
    grades: list[str] = field(default_factory=lambda: ["A", "B"])
    books: list[str] = field(default_factory=list)  # vide = tous les target_books
    reping_ev_delta: float = 0.02  # ré-alerter si l'EV progresse d'au moins 2 points
    max_per_run: int = 15
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    discord_webhook_url: str = ""
    ntfy_topic: str = ""  # https://ntfy.sh/<topic> : notifications push gratuites sur téléphone
    site_url: str = ""


@dataclass
class PathsConfig:
    state_dir: str = "state"
    web_data_dir: str = "web/data"


@dataclass
class Config:
    strategy: StrategyConfig = field(default_factory=StrategyConfig)
    staking: StakingConfig = field(default_factory=StakingConfig)
    api: ApiConfig = field(default_factory=ApiConfig)
    alerts: AlertConfig = field(default_factory=AlertConfig)
    paths: PathsConfig = field(default_factory=PathsConfig)
    source: str = "direct"  # "direct" (gratuit sans clé) | "the-odds-api" | "demo"
    scan_interval_min: float = 15.0

    def public_dict(self) -> dict[str, Any]:
        """Sous-ensemble non sensible exporté vers le site."""
        s, k = self.strategy, self.staking
        return {
            "source_mode": self.source,
            "min_ev": s.min_ev,
            "max_ev": s.max_ev,
            "min_odds": s.min_odds,
            "max_odds": s.max_odds,
            "devig": s.devig,
            "kelly_fraction": k.kelly_fraction,
            "max_stake_pct": k.max_stake_pct,
            "bankroll": k.bankroll,
            "reference_books": list(s.reference_books),
            "target_books": list(s.target_books),
            "max_ref_margin": s.max_ref_margin,
            "alert_min_ev": self.alerts.min_ev,
            "alert_grades": list(self.alerts.grades),
        }


class ConfigError(ValueError):
    pass


def _apply(obj: Any, data: dict[str, Any], section: str) -> None:
    known = {f.name: f for f in fields(obj)}
    for key, value in data.items():
        if key not in known:
            raise ConfigError(f"clé inconnue [{section}].{key}")
        current = getattr(obj, key)
        if isinstance(current, float) and isinstance(value, int):
            value = float(value)
        if current is not None and not isinstance(value, type(current)) and not (
            isinstance(current, float) and isinstance(value, (int, float))
        ):
            raise ConfigError(f"[{section}].{key}: type attendu {type(current).__name__}")
        setattr(obj, key, value)


def validate(cfg: Config) -> None:
    from .devig import METHODS

    s, k = cfg.strategy, cfg.staking
    if s.devig not in METHODS:
        raise ConfigError(f"strategy.devig doit être parmi {METHODS}")
    if not 0 <= s.min_ev < s.max_ev:
        raise ConfigError("il faut 0 ≤ min_ev < max_ev")
    if not 1.0 < s.min_odds < s.max_odds:
        raise ConfigError("il faut 1 < min_odds < max_odds")
    if not 0 < k.kelly_fraction <= 1:
        raise ConfigError("kelly_fraction doit être dans ]0, 1]")
    if not 0 < k.max_stake_pct <= 0.2:
        raise ConfigError("max_stake_pct doit être dans ]0, 0.2]")
    if k.bankroll <= 0:
        raise ConfigError("bankroll doit être > 0")
    if not s.reference_books:
        raise ConfigError("au moins un bookmaker de référence est requis")
    if not s.target_books:
        raise ConfigError("au moins un bookmaker cible est requis")
    if set(s.reference_books) & set(s.target_books):
        raise ConfigError("un bookmaker ne peut pas être à la fois référence et cible")


    if cfg.source not in ("direct", "the-odds-api", "demo"):
        raise ConfigError("source doit être 'direct', 'the-odds-api' ou 'demo'")


def load(path: str | os.PathLike[str] | None = None) -> Config:
    cfg = Config()
    p = Path(path) if path else Path(os.environ.get("VALUEBET_CONFIG", "config.toml"))
    if p.exists():
        with p.open("rb") as fh:
            data = tomllib.load(fh)
        for section in ("strategy", "staking", "api", "alerts", "paths"):
            if section in data:
                _apply(getattr(cfg, section), data.pop(section), section)
        if "scan_interval_min" in data:
            cfg.scan_interval_min = float(data.pop("scan_interval_min"))
        if "source" in data:
            cfg.source = str(data.pop("source"))
        if data:
            raise ConfigError(f"sections inconnues: {', '.join(data)}")
    elif path:
        raise ConfigError(f"fichier de configuration introuvable: {p}")

    env = os.environ
    cfg.api.api_key = env.get("ODDS_API_KEY", cfg.api.api_key)
    cfg.alerts.telegram_bot_token = env.get("TELEGRAM_BOT_TOKEN", cfg.alerts.telegram_bot_token)
    cfg.alerts.telegram_chat_id = env.get("TELEGRAM_CHAT_ID", cfg.alerts.telegram_chat_id)
    cfg.alerts.discord_webhook_url = env.get("DISCORD_WEBHOOK_URL", cfg.alerts.discord_webhook_url)
    cfg.alerts.ntfy_topic = env.get("NTFY_TOPIC", cfg.alerts.ntfy_topic)
    cfg.alerts.site_url = env.get("SITE_URL", cfg.alerts.site_url)
    if env.get("BANKROLL"):
        cfg.staking.bankroll = float(env["BANKROLL"])
    validate(cfg)
    return cfg
