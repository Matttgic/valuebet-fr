"""CLI du module hippique : `python3 -m valuebet.turf <scan|backtest>`."""

from __future__ import annotations

import argparse
import logging

from . import backtest as bt
from . import scan as sc


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="valuebet.turf", description="Module hippique PMU (expérimental)")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scan", help="Scanne les courses PMU du jour et génère turf.json")
    s.add_argument("--date", default="today", help="today ou YYYY-MM-DD")
    s.add_argument("--out", default="web/data/turf.json")
    s.add_argument("--cache-dir", default=".cache/pmu")

    b = sub.add_parser("backtest", help="Lance le backtest walk-forward sur l'historique PMU réel")
    b.add_argument("--days", type=int, default=45, help="Nombre de jours passés à télécharger")
    b.add_argument("--france-only", action="store_true", help="Limiter aux hippodromes français")
    b.add_argument("--cache-dir", default=".cache/pmu")

    args = p.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    if args.cmd == "scan":
        data = sc.run_scan(args.date, args.out, cache_dir=args.cache_dir)
        print(f"[turf] {data['date']} : {len(data['races'])} courses | {len(data['picks'])} picks -> {args.out}")
        return 0
    if args.cmd == "backtest":
        rep = bt.run_backtest(args.days, only_france=args.france_only, cache_dir=args.cache_dir)
        print(
            f"[turf backtest] {rep['period']} | {rep['n_races']} courses OOS | "
            f"{rep['n_bets']} paris | ROI {rep['roi']:+.2%} | z={rep['z_score']:+.2f} | "
            f"params α={rep['params']['alpha']:.3f} β={rep['params']['beta']:+.3f} γ={rep['params']['gamma']:+.3f}"
        )
        print(f"  Verdict : {rep['verdict']}")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
