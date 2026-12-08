# Contrat de données (moteur Python → site statique)

Le moteur écrit des fichiers JSON dans `web/data/`. Le site (`web/`) les lit en `fetch()` relatif
(`./data/<fichier>.json`) et les recharge toutes les 60 s. Tous les horodatages sont en ISO‑8601 UTC
(`2026-12-07T20:45:00Z`). Les cotes sont décimales. Les probabilités sont dans [0, 1]. Les EV sont des
fractions (`0.054` = +5,4 %).

## 1. `web/data/opportunities.json` — value bets sport (actuels)

```json
{
  "schema": 1,
  "generated_at": "2026-12-07T20:45:00Z",
  "source": "direct",                  // "direct" (sans clé) | "the-odds-api" | "demo"
  "next_scan_at": "2026-12-07T21:00:00Z",
  "quota": { "remaining": null, "used": 0, "last_cost": 0, "daily_budget": null, "mode": "direct-unlimited" },
  "config": {
    "min_ev": 0.02, "max_ev": 0.25, "min_odds": 1.3, "max_odds": 8.0,
    "devig": "power", "kelly_fraction": 0.25, "max_stake_pct": 0.02, "bankroll": 1000,
    "reference_books": ["pinnacle", "betfair_ex_eu"],
    "target_books": ["parionssport_fr", "betclic_fr", "netbet_fr", "winamax_fr", "unibet_fr", "pmu_fr"]
  },
  "stats": { "events_scanned": 248, "markets_scanned": 4700, "opportunities": 7, "suspects": 0, "sports_scanned": 30 },
  "closest": [ /* jusqu'à 15 marchés réels les plus proches du seuil min_ev (même schéma qu'opportunities) */ ],
  "opportunities": [
    {
      "id": "a1b2c3d4e5",                 // stable: hash(event_id, market, selection, point, bookmaker)
      "sport_key": "soccer_france_ligue_one",
      "sport_title": "Ligue 1",
      "sport_group": "Football",
      "event_id": "e912…",
      "home": "Paris Saint Germain",
      "away": "Lyon",
      "commence_time": "2026-12-08T20:00:00Z",
      "market": "h2h",                    // h2h | totals | spreads
      "market_label": "1N2",              // libellé FR : "1N2", "Vainqueur", "Plus/Moins 2.5", "Handicap -1.5"
      "selection": "Paris Saint Germain", // nom d'issue ; pour totals: "Over"/"Under" ; "Draw" pour le nul
      "selection_label": "PSG gagne",     // libellé FR lisible
      "point": null,                      // ligne pour totals/spreads
      "bookmaker": "winamax_fr",
      "bookmaker_title": "Winamax",
      "bookmaker_url": "https://www.winamax.fr/paris-sportifs",
      "odds": 2.10,
      "fair_prob": 0.5128,
      "fair_odds": 1.95,
      "ev": 0.0769,
      "robust": true,                     // EV > 0 avec toutes les méthodes de dévig
      "ev_by_method": { "multiplicative": 0.071, "additive": 0.08, "power": 0.0769, "shin": 0.074 },
      "kelly": 0.018,                     // fraction de bankroll déjà multipliée par kelly_fraction et plafonnée
      "stake": 18.0,                      // en € pour la bankroll de config (le site recalcule avec la bankroll locale)
      "grade": "A",                       // A | B | C
      "score": 82,                        // 0-100, sert au tri
      "suspect": false,                   // true = trop beau pour être vrai (pas d'alerte)
      "flags": ["near_kickoff"],          // infos : near_kickoff | stale_target | thin_reference | best_price | high_odds
      "reference": {
        "books": ["pinnacle"],
        "odds": { "Paris Saint Germain": 1.98, "Draw": 3.70, "Lyon": 4.10 },
        "margin": 0.026,
        "method": "power",
        "age_s": 95
      },
      "other_books": [ { "book": "betclic_fr", "title": "Betclic", "odds": 2.00 } ],
      "first_seen": "2026-12-07T20:15:00Z",
      "odds_updated_at": "2026-12-07T20:43:10Z"
    }
  ],
  "bookmakers": [
    { "key": "winamax_fr", "title": "Winamax", "role": "target", "url": "https://www.winamax.fr/paris-sportifs",
      "events": 98, "avg_margin": 0.071, "opportunities": 3 }
  ],
  "history": [ { "ts": "2026-12-07T20:30:00Z", "count": 5, "avg_ev": 0.041 } ]  // ≤ 200 derniers scans
}
```

## 2. `web/data/performance.json` — track record automatique (paper trading + CLV)

Chaque alerte émise est suivie : cote de clôture de la référence (CLV) puis résultat.

```json
{
  "schema": 1,
  "generated_at": "2026-12-07T20:45:00Z",
  "summary": {
    "n_alerts": 140, "n_settled": 120, "n_with_clv": 131,
    "avg_clv": 0.021,            // moyenne de (cote prise / cote juste de clôture) - 1
    "pct_beat_close": 0.64,
    "flat_profit": 6.4,          // en unités, mise 1u par alerte
    "flat_roi": 0.053,
    "kelly_profit": 42.0,        // en € (bankroll de config)
    "expected_profit": 5.1,      // somme des EV en unités
    "hit_rate": 0.47, "avg_odds": 2.31
  },
  "by_bookmaker": [ { "key": "winamax_fr", "title": "Winamax", "n": 50, "avg_clv": 0.025, "roi": 0.07 } ],
  "by_sport":     [ { "key": "Football", "n": 80, "avg_clv": 0.02, "roi": 0.04 } ],
  "equity": [ { "ts": "2026-12-01T21:00:00Z", "flat": 1.1, "expected": 0.05 } ],   // cumulés, ordre chrono
  "bets": [
    {
      "id": "a1b2c3d4e5", "alerted_at": "...", "commence_time": "...",
      "sport_group": "Football", "sport_title": "Ligue 1", "event": "PSG – Lyon",
      "market_label": "1N2", "selection_label": "PSG gagne",
      "bookmaker": "winamax_fr", "bookmaker_title": "Winamax",
      "odds": 2.10, "fair_odds": 1.95, "ev": 0.0769,
      "closing_fair_odds": 1.90, "clv": 0.105,     // null si pas encore de clôture
      "result": "won",                               // pending | won | lost | void
      "profit": 1.10                                  // en unités (null si pending)
    }
  ]
}
```

## 3. `web/data/turf.json` — module hippique (PMU, expérimental)

```json
{
  "schema": 1,
  "generated_at": "2026-12-07T12:00:00Z",
  "date": "2026-12-07",
  "model": { "name": "fl-bias-logit", "version": 1, "takeout_simple_gagnant": 0.16, "notes": "…" },
  "picks": [
    { "race_id": "R1C3", "hippodrome": "VINCENNES", "start": "2026-12-07T13:50:00Z",
      "num": 7, "name": "IDAO DE …", "odds_ref": 6.5, "odds_live": 8.2,
      "model_prob": 0.142, "fair_odds": 7.04, "ev": 0.165, "stake_units": 0.5, "reason": "…" }
  ],
  "races": [
    { "race_id": "R1C3", "hippodrome": "VINCENNES", "label": "PRIX …", "start": "…",
      "discipline": "ATTELE", "distance": 2700, "n_runners": 14, "status": "open",   // open | closed | done
      "runners": [ { "num": 7, "name": "…", "odds_ref": 6.5, "odds_live": 8.2, "model_prob": 0.142,
                     "ev": 0.165, "pick": true, "finish": null } ] }
  ],
  "backtest": {
    "period": "2026-09-01 → 2026-12-06", "n_races": 3100, "n_bets": 410,
    "roi": -0.04, "hit_rate": 0.12, "avg_odds": 9.1, "max_drawdown": 31.0,
    "by_odds_bucket": [ { "bucket": "1-3", "n": 90, "roi": -0.06, "win_rate": 0.41, "implied": 0.44 } ],
    "verdict": "Texte honnête en français sur ce que montre le backtest."
  }
}
```

Le site doit fonctionner même si un fichier est absent (afficher un état vide propre).
