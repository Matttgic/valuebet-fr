# EdgeFR — Système de Value Betting 100 % Gratuit pour la France (ANJ & PMU)

> **Détection automatique de value bets sans clé API ni limite de quota** : compare en direct les cotes *sharp* de **Pinnacle** (API Guest publique) aux bookmakers français agréés ANJ (**Parions Sport FDJ**, **Unibet FR**, **NetBet FR**, **Betclic FR**), avec suivi automatique de la **Closing Line Value (CLV)**, règlement automatique des scores via **ESPN** (paper trading), gestion de bankroll **Kelly fractionné**, alertes push gratuites, et **module hippique PMU** simulé sur 1 655 courses réelles.

![Interface principale EdgeFR](./docs/screenshots/01-desktop-value-bets.png)

---

## Collecte 100 % directe, gratuite et illimitée (sans The Odds API)

| Source | Rôle | Protocole public utilisé | Coût / Quota |
| --- | --- | --- | --- |
| **Pinnacle** | Référence *sharp* (marge ~2–3 %) | API Guest publique Arcadia (`guest.api.arcadia.pinnacle.com`) — *moneyline, totals, spreads* | **0 € · Illimité** |
| **Parions Sport (FDJ)** | Cible ANJ (**zéro limitation en tabac**) | Base d'offre publique officielle SQLite FDJ (`spdv_mobile_offre.sqlite.zip`) — *1N2, Face-à-Face, Plus/Moins, Handicap* | **0 € · Illimité** |
| **Unibet FR** | Cible ANJ | Pages SSR publiques sur 16 ligues & sports majeurs (Football, NBA, Tennis, Rugby, Hockey, Handball) | **0 € · Illimité** |
| **NetBet FR** | Cible ANJ | Pages SSR publiques sur 26 ligues — *1N2 / Face-à-Face, Plus/Moins, Handicap 2 choix* | **0 € · Illimité** |
| **Betclic FR** | Cible ANJ | Pages SSR publiques (`ng-state` JSON) sur 22 ligues (actif en local ; bloqué en HTTP 403 sur IP cloud GitHub) | **0 € · Illimité** |
| **ESPN Scoreboard** | Règlement paper trading | API publique Scoreboard (`site.api.espn.com`) — règlement automatique gagné/perdu | **0 € · Illimité** |
| **PMU Hippique** | Observatoire & simulation Turf | API JSON publique PMU (`online.turfinfo.api.pmu.fr`) | **0 € · Illimité** |

> **Transparence anti-bot** : EdgeFR ne contourne aucun système anti-bot, CAPTCHA ou Cloudflare. Les sites protégés (Winamax, Betsson, Bwin) ne sont pas collectés directement ; le moteur reste compatible avec `--source the-odds-api` en option.

---

## Ce qui est livré

- **Moteur Python 3.12 sans aucune dépendance externe** (`valuebet/`) :
  - **Appariement cross-bookmaker bilingue strict** (`valuebet/sources/matcher.py`) : normalisation FR/EN, aliases clubs/NBA/NHL/tennis, garde-fous anti-faux-positifs (rejet des écarts Femmes/U21/Réserves, écart horaire > 90 min, contrôle anti-inversion de favori).
  - **4 méthodes de dévig** (`valuebet/devig.py`) : *Power*, *Shin*, *Multiplicative*, *Additive* + contrôle de robustesse multi-méthode.
  - **8 garde-fous anti-pièges** (`valuebet/engine.py`) : EV bornée (`1 %` → `25 %`), détection automatique des cotes aberrantes / *outliers* classées **suspectes**, marge max de la référence (`≤ 7 %`), fraîcheur des cotes, intégrité 1N2 vs 2 issues.
  - **Suivi automatique CLV & paper trading auto-réglé** (`valuebet/tracker.py` + `valuebet/sources/espn_scores.py`) + **alertes push gratuites** (`valuebet/alerts.py` : **ntfy.sh**, **Telegram**, **Discord**).
- **Module hippique PMU** (`valuebet/turf/`) : backtest walk-forward sans fuite sur **1 655 courses PMU françaises réelles** (719 paris simulés « Modèle + Steam ») avec courbe d'équité, comparaison aux favoris et **verdict 100 % honnête** ([`docs/HIPPIQUE.md`](./docs/HIPPIQUE.md)).
- **Site web statique en 6 onglets** (`web/`) : zéro build, thème sombre *Obsidian* & clair *Editorial*, radar temps réel des cotes ANJ les plus proches de la value, tiroir d'analyse détaillé, notifications navigateur + son, journal personnel en `localStorage` (export/import CSV & JSON) et PWA installable.
- **Automatisation 100 % gratuite** (`.github/workflows/scan.yml`) : scan direct automatique à minutes décalées (`4,19,34,49 * * * *`) sur GitHub Actions + hébergement gratuit sur GitHub Pages. *(Note : le planificateur gratuit de GitHub Actions peut avoir 5 à 25 min de latence aux heures de pointe ; pour du temps réel toutes les 3 minutes avec Betclic inclus, lancez `python3 -m valuebet watch --interval 180` en local.)*

---

## Démarrage rapide en local (30 secondes)

```bash
# 1. Lancer un scan RÉEL gratuit (Pinnacle + Parions Sport FDJ + Betclic + NetBet)
python3 -m valuebet scan --turf

# 2. Ou lancer une surveillance continue en local toutes les 3 minutes (zéro quota !)
python3 -m valuebet watch --interval 180

# 3. Ouvrir le tableau de bord en local
python3 -m valuebet serve --port 8765
# → http://127.0.0.1:8765

# 4. (Optionnel) Mode démo hors-ligne ou validation Monte Carlo
python3 -m valuebet demo
python3 -m valuebet backtest --days 60
pytest -v
```

---

## Activer les alertes push gratuites sur téléphone (2 minutes)

Le site et la collecte directe tournent déjà **sans aucune clé API** sur GitHub Actions toutes les 15 minutes. Pour recevoir une alerte sur téléphone dès qu'une value bet `≥ +3 %` (Grade A/B) apparaît :

1. **Méthode la plus simple (ntfy.sh, gratuit, sans compte)** :
   - Installez l'application gratuite **ntfy** (iOS / Android) et abonnez-vous à un sujet secret (ex. `edgefr-moncode987`).
   - Dans le dépôt GitHub → *Settings → Secrets and variables → Actions*, ajoutez le secret `NTFY_TOPIC` = `edgefr-moncode987`.
2. **Ou Telegram** : créez un bot via `@BotFather` puis ajoutez `TELEGRAM_BOT_TOKEN` et `TELEGRAM_CHAT_ID`.
3. **Ou Discord** : ajoutez `DISCORD_WEBHOOK_URL` d'un salon privé.

---

## Documentation détaillée

- [`docs/STRATEGIE.md`](./docs/STRATEGIE.md) — Guide complet : *Sharp vs Soft*, dévig (Power/Shin), garde-fous, Kelly fractionné, CLV et gestion des limitations de comptes en France.
- [`docs/HIPPIQUE.md`](./docs/HIPPIQUE.md) — Résultats chiffrés réels du backtest PMU (1 655 courses françaises) et verdict honnête sur le pari mutuel.
- [`docs/DATA_CONTRACT.md`](./docs/DATA_CONTRACT.md) — Schéma JSON exact entre le moteur Python et l'interface statique.

---

## Avertissement légal & Jeu responsable

- Les jeux d'argent et de hasard sont **interdits aux mineurs (-18 ans)**.
- Jouez exclusivement sur des **opérateurs agréés par l'ANJ** (`anj.fr`). Pinnacle et Betfair sont utilisés uniquement comme **références mathématiques** pour estimer la cote juste, jamais pour parier depuis la France.
- Jouer comporte des risques : endettement, isolement, dépendance. Pour être aidé, appelez le **09 74 75 13 13** (Joueurs Info Service, appel non surtaxé, 7j/7).
