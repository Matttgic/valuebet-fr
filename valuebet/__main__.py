"""Interface en ligne de commande : `python3 -m valuebet <commande>`.

Commandes :
  scan        Lance un scan réel (The Odds API si ODDS_API_KEY est défini, sinon démo avec --fallback-demo).
  demo        Lance un scan complet sur données synthétiques réalistes (aucune clé requise).
  plan        Affiche le plan de consommation de crédits sans consommer de quota de cotes.
  check       Valide la configuration et les canaux d'alerte configurés.
  backtest    Lance une simulation Monte Carlo du moteur (sharp vs soft + Kelly fractionné vs naïf).
  serve       Sert le site statique `web/` en local (ex. http://127.0.0.1:8765).
"""

from __future__ import annotations

import argparse
import functools
import http.server
import logging
import math
import random
import statistics
import sys
from pathlib import Path

from . import alerts as al
from . import config as cfg_mod
from . import devig as dv
from . import runner
from .engine import scan_events
from .models import utcnow
from .sources import demo
from .staking import kelly_stake_fraction


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def _cmd_scan(args: argparse.Namespace) -> int:
    cfg = cfg_mod.load(args.config)
    if args.no_alerts:
        cfg.alerts.enabled = False
    mode = args.source or cfg.source

    if mode == "direct":
        report = runner.run_direct(cfg, send_alerts=not args.no_alerts)
        print(report.summary())
        if args.turf:
            _run_turf_optional(Path(cfg.paths.web_data_dir) / "turf.json")
        return 0 if report.sports_scanned or not report.errors else 1

    if mode == "demo":
        report = runner.run_demo(cfg, seed=args.seed)
        print(report.summary())
        return 0

    if not cfg.api.api_key:
        if args.fallback_demo:
            logging.info("ODDS_API_KEY absent : bascule en mode démo (--fallback-demo).")
            report = runner.run_demo(cfg, seed=args.seed)
            print(report.summary())
            return 0
        print(
            "Erreur : ODDS_API_KEY non défini. Utilisez `--source direct` (gratuit sans clé) "
            "ou définissez ODDS_API_KEY.",
            file=sys.stderr,
        )
        return 2

    force = args.sport or None
    report = runner.run_api(cfg, send_alerts=not args.no_alerts, force_sports=force)
    print(report.summary())
    if args.turf:
        _run_turf_optional(Path(cfg.paths.web_data_dir) / "turf.json")
    return 0 if not report.errors or report.sports_scanned else 1


def _cmd_watch(args: argparse.Namespace) -> int:
    """Boucle locale continue en mode direct (sans quota : ex. toutes les 3–5 min)."""
    import time

    cfg = cfg_mod.load(args.config)
    if args.no_alerts:
        cfg.alerts.enabled = False
    interval = max(60, int(args.interval))
    logging.info("Surveillance continue en mode direct toutes les %d s (Ctrl+C pour arrêter).", interval)
    try:
        while True:
            report = runner.run_direct(cfg, send_alerts=not args.no_alerts)
            print(report.summary(), flush=True)
            time.sleep(interval)
    except KeyboardInterrupt:
        print("\nArrêt propre.")
        return 0


def _run_turf_optional(out_path: Path) -> None:
    try:
        from .turf.scan import run_scan
    except ImportError:
        logging.warning("Module hippique non disponible.")
        return
    try:
        data = run_scan(date_str=None, out_path=out_path)
        print(f"[turf] {len(data.get('races', []))} courses | {len(data.get('picks', []))} picks -> {out_path}")
    except Exception as exc:  # pragma: no cover - réseau externe
        logging.error("Échec scan hippique: %s", exc)


def _cmd_demo(args: argparse.Namespace) -> int:
    cfg = cfg_mod.load(args.config)
    if args.state_dir:
        cfg.paths.state_dir = args.state_dir
    if args.web_data_dir:
        cfg.paths.web_data_dir = args.web_data_dir
    report = runner.run_demo(cfg, seed=args.seed)
    print(report.summary())
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    try:
        cfg = cfg_mod.load(args.config)
    except cfg_mod.ConfigError as e:
        print(f"Configuration invalide : {e}", file=sys.stderr)
        return 2
    channels = al.channels_configured(cfg)
    print("Configuration valide.")
    print(f"  Mode       : {cfg.source} ({'gratuit sans clé ni quota' if cfg.source == 'direct' else cfg.source})")
    print(f"  Références : {', '.join(cfg.strategy.reference_books)} (dévig : {cfg.strategy.devig})")
    print(f"  Cibles ANJ : {', '.join(cfg.strategy.target_books)}")
    print(f"  Seuils     : EV [{cfg.strategy.min_ev:.1%}, {cfg.strategy.max_ev:.1%}] | "
          f"cotes [{cfg.strategy.min_odds:.2f}, {cfg.strategy.max_odds:.2f}]")
    print(f"  Kelly      : {cfg.staking.kelly_fraction:.0%} Kelly, cap {cfg.staking.max_stake_pct:.1%}, "
          f"bankroll {cfg.staking.bankroll:.0f} €")
    print(f"  Clé API    : {'définie' if cfg.api.api_key else 'non requise en mode direct'}")
    print(f"  Alertes    : {', '.join(channels) if channels else 'aucun canal configuré'}")
    return 0


def _cmd_backtest(args: argparse.Namespace) -> int:
    """Validation Monte Carlo du moteur : compare value betting (sharp-devig + Kelly) vs pari naïf."""
    cfg = cfg_mod.load(args.config)
    rng = random.Random(args.seed)
    n_days = args.days
    now = utcnow()

    flat_pnls: list[float] = []
    ev_list: list[float] = []
    var_sum = 0.0
    naive_pnls: list[float] = []
    bankroll_qkelly = 1000.0
    bankroll_full = 1000.0
    peak_q = bankroll_qkelly
    max_dd_q = 0.0

    for day in range(n_days):
        events = demo.generate(seed=args.seed + day * 37, now=now)
        res = scan_events(events, cfg, now)
        for opp in res.opportunities:
            if opp.suspect or opp.grade == "C":
                continue
            # La « vraie » probabilité est proche de la cote dévigée Pinnacle (avec bruit d'estimation ±1,5 %)
            true_p = min(0.95, max(0.05, opp.fair_prob * (1.0 + rng.gauss(0.0, 0.015))))
            won = rng.random() < true_p
            flat_pnls.append((opp.odds - 1.0) if won else -1.0)
            ev_list.append(opp.ev)
            var_sum += true_p * (1.0 - true_p) * (opp.odds ** 2)

            fq = kelly_stake_fraction(opp.fair_prob, opp.odds, cfg.staking.kelly_fraction, cfg.staking.max_stake_pct)
            ff = kelly_stake_fraction(opp.fair_prob, opp.odds, 1.0, 0.25)
            bankroll_qkelly *= 1.0 + (fq * (opp.odds - 1.0) if won else -fq)
            bankroll_full *= 1.0 + (ff * (opp.odds - 1.0) if won else -ff)
            peak_q = max(peak_q, bankroll_qkelly)
            max_dd_q = max(max_dd_q, (peak_q - bankroll_qkelly) / peak_q)

        # Contrôle : parier au hasard sur un bookmaker FR (marge ~8 %)
        for ev in events[:4]:
            for b in cfg.strategy.target_books:
                if b in ev.books and "h2h" in ev.books[b].markets and "pinnacle" in ev.books:
                    pin = ev.books["pinnacle"].markets["h2h"].outcomes
                    tgt = ev.books[b].markets["h2h"].outcomes
                    if len(pin) == len(tgt):
                        probs = dv.devig([o.price for o in pin], "power")
                        idx = rng.randrange(len(tgt))
                        won = rng.random() < probs[idx]
                        naive_pnls.append((tgt[idx].price - 1.0) if won else -1.0)
                        break

    n = len(flat_pnls)
    roi = sum(flat_pnls) / n if n else 0.0
    exp_roi = statistics.fmean(ev_list) if ev_list else 0.0
    naive_roi = sum(naive_pnls) / len(naive_pnls) if naive_pnls else 0.0
    print(f"Simulation Monte Carlo sur {n_days} journées synthétiques (graine {args.seed}) :")
    print(f"  Paris value (A/B) : {n} paris | EV moyenne {exp_roi:+.2%} | ROI flat réalisé {roi:+.2%}")
    print(f"  Bankroll 1/4 Kelly : 1000 € -> {bankroll_qkelly:.0f} € (max drawdown {max_dd_q:.1%})")
    print(f"  Bankroll Full Kelly: 1000 € -> {bankroll_full:.0f} € (variance bien plus forte)")
    print(f"  Contrôle naïf (FR) : {len(naive_pnls)} paris | ROI {naive_roi:+.2%} (coût de la marge bookmaker)")
    if n > 0 and var_sum > 0:
        z = sum(flat_pnls) / math.sqrt(var_sum)
        print(f"  Significativité z = {z:.2f} (contre H0 : espérance nulle)")
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    directory = Path(args.dir).resolve()
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(directory))
    server = http.server.ThreadingHTTPServer((args.host, args.port), handler)
    print(f"Serveur local : http://{args.host}:{args.port} (dossier {directory})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="valuebet", description="ValueBet FR — détection de value bets (bookmakers ANJ)")
    p.add_argument("-c", "--config", default=None, help="Chemin vers config.toml")
    p.add_argument("-v", "--verbose", action="store_true", help="Logs détaillés")
    sub = p.add_subparsers(dest="cmd", required=True)

    sc = sub.add_parser("scan", help="Scan réel (mode direct gratuit sans clé par défaut, ou the-odds-api)")
    sc.add_argument("--source", choices=("direct", "the-odds-api", "demo"), default=None,
                    help="Source de cotes (défaut : config.toml → direct)")
    sc.add_argument("--fallback-demo", action="store_true", help="Bascule démo si mode API sans ODDS_API_KEY")
    sc.add_argument("--no-alerts", action="store_true", help="Ne pas envoyer d'alertes")
    sc.add_argument("--sport", action="append", help="Forcer un ou plusieurs sport_key (mode API)")
    sc.add_argument("--seed", type=int, default=None, help="Graine (si mode démo)")
    sc.add_argument("--turf", action="store_true", help="Exécute aussi le scan hippique PMU")
    sc.set_defaults(func=_cmd_scan)

    wt = sub.add_parser("watch", help="Surveillance continue locale en mode direct (sans quota)")
    wt.add_argument("--interval", type=int, default=180, help="Secondes entre deux scans (défaut : 180 s)")
    wt.add_argument("--no-alerts", action="store_true", help="Ne pas envoyer d'alertes")
    wt.set_defaults(func=_cmd_watch)

    dm = sub.add_parser("demo", help="Génère des données synthétiques complètes (sans clé API)")
    dm.add_argument("--seed", type=int, default=7, help="Graine déterministe")
    dm.add_argument("--state-dir", default=None)
    dm.add_argument("--web-data-dir", default=None)
    dm.set_defaults(func=_cmd_demo)

    ck = sub.add_parser("check", help="Vérifie la configuration")
    ck.set_defaults(func=_cmd_check)

    bt = sub.add_parser("backtest", help="Simulation Monte Carlo de validation de la stratégie")
    bt.add_argument("--days", type=int, default=60)
    bt.add_argument("--seed", type=int, default=123)
    bt.set_defaults(func=_cmd_backtest)

    sv = sub.add_parser("serve", help="Sert le site statique web/ en local")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8765)
    sv.add_argument("--dir", default="web")
    sv.set_defaults(func=_cmd_serve)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging(args.verbose)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
