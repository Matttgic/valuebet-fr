# EdgeFR — Système de Value Betting pour la France (ANJ & PMU)

> **Détection automatique de value bets** sur les bookmakers français agréés ANJ (**Winamax**, **Betclic**, **Unibet**, **PMU Sport**, **NetBet**) par comparaison avec les bookmakers *sharp* (**Pinnacle**, **Betfair Exchange**), suivi automatique de la **Closing Line Value (CLV)**, gestion de bankroll **Kelly fractionné**, alertes push gratuites, et **module hippique PMU** avec backtest quantitatif honnête.

![Interface principale EdgeFR](./docs/screenshots/01-desktop-value-bets.png)

---

## Ce qui est livré

- **Moteur Python 3.12 sans aucune dépendance externe** (`valuebet/`) :
  - **4 méthodes de dévig** (`valuebet/devig.py`) : *Power*, *Shin*, *Multiplicative*, *Additive* + contrôle de robustesse multi-méthode et fusion log-odds de plusieurs références.
  - **8 garde-fous anti-pièges** (`valuebet/engine.py`) : filtre sur la marge sharp, fraîcheur des cotes, intégrité 1N2 vs 2 issues, détection des cotes suspectes/outliers, plage de cotes et fenêtre horaire.
  - **Planificateur de quota intelligent** (`valuebet/budget.py`) : exploite les endpoints gratuits `/sports` et `/events` de The Odds API pour concentrer les **500 crédits gratuits/mois** sur les matchs imminents (là où l'edge et la précision Pinnacle sont maximaux).
  - **Suivi automatique CLV & paper trading** (`valuebet/tracker.py`) : capture la cote juste juste avant le coup d'envoi et règle automatiquement les résultats (1N2, vainqueur, totaux, handicaps asiatiques inclus).
  - **Alertes temps réel gratuites** (`valuebet/alerts.py`) : **Telegram**, **Discord** et **ntfy.sh** (push mobile sans compte), avec dédoublonnage et ré-alerte si l'EV progresse nettement.
- **Module hippique PMU** (`valuebet/turf/`) : client PMU avec cache disque, modèle logit conditionnel calibré par maximum de vraisemblance (Newton-Raphson pur Python), backtest walk-forward sans fuite sur **1 655 courses PMU françaises réelles** et **verdict 100 % honnête** (voir [`docs/HIPPIQUE.md`](./docs/HIPPIQUE.md)).
- **Site web statique en onglets** (`web/`) : zéro build, zéro dépendance, thème sombre *Obsidian* & clair *Editorial*, raccourcis clavier `1–6`, graphiques SVG faits main, tiroir d'analyse détaillé, notifications navigateur + son, journal personnel en `localStorage` (export/import CSV & JSON) et PWA installable sur mobile.
- **Automatisation 100 % gratuite** (`.github/workflows/scan.yml`) : scan automatique via GitHub Actions + hébergement gratuit sur GitHub Pages.
- **Suite de tests complète hors-ligne** (`tests/`) : > 70 tests couvrant les maths de dévig, tous les garde-fous du moteur, le quota, la CLV, les alertes, le client API et le module hippique.

---

## Démarrage rapide en local (30 secondes)

```bash
# 1. Vérifier la configuration
python3 -m valuebet check

# 2. Générer un jeu de données complet en mode démo (aucune clé requise)
python3 -m valuebet demo

# 3. (Optionnel) Scanner les vraies courses PMU du jour
python3 -m valuebet.turf scan --date today --out web/data/turf.json

# 4. Ouvrir le site en local
python3 -m valuebet serve --port 8765
# → http://127.0.0.1:8765
```

### Lancer les tests et la validation Monte Carlo

```bash
pip install pytest
pytest -v
python3 -m valuebet backtest --days 60
```

---

## Passer en production 100 % gratuite (GitHub Actions + GitHub Pages)

1. **Obtenir une clé gratuite The Odds API** (500 crédits/mois, sans carte bancaire) :
   inscrivez-vous sur [the-odds-api.com](https://the-odds-api.com/).
2. **Configurer les secrets du dépôt** (*Settings → Secrets and variables → Actions*) :
   - `ODDS_API_KEY` : votre clé The Odds API.
   - *(Optionnel — choisissez un ou plusieurs canaux d'alerte gratuits)* :
     - **ntfy.sh** (le plus simple sur téléphone) : installez l'app gratuite *ntfy*, abonnez-vous à un sujet secret (ex. `edgefr-moncode987`) et ajoutez le secret `NTFY_TOPIC`.
     - **Telegram** : créez un bot via `@BotFather`, puis renseignez `TELEGRAM_BOT_TOKEN` et `TELEGRAM_CHAT_ID`.
     - **Discord** : créez un webhook dans un salon privé et renseignez `DISCORD_WEBHOOK_URL`.
3. **Activer GitHub Pages** (*Settings → Pages → Source : GitHub Actions*).
4. **Lancer le premier scan** (*Actions → Scan cotes & Déploiement Pages → Run workflow*). Le workflow tournera ensuite automatiquement toutes les 30 minutes, en pilotant votre budget de crédits au plus juste.

---

## Coûts : 100 % gratuit vs options payantes pertinentes

| Option | Coût | Ce que vous obtenez | Pertinence |
| --- | ---: | --- | --- |
| **Stack actuelle** (The Odds API Free + PMU API + GitHub Actions/Pages + ntfy/Telegram) | **0 €/mois** | 500 crédits/mois (~16/jour), 5 bookmakers ANJ (`Winamax`, `Betclic`, `Unibet`, `PMU`, `NetBet`), Pinnacle + Betfair, alertes push | Idéal pour démarrer, valider sa CLV et tester la discipline sans frais. |
| **The Odds API Starter** (20 000 crédits/mois) | **~30 $/mois** | Scans toutes les 5–10 min sur toutes les ligues + marchés `totals` et `spreads` | Très pertinent dès que votre bankroll dépasse ~1 500–2 000 € (l'edge supplémentaire couvre largement l'abonnement). |
| **Odds-API.io / OddsPapi** (APIs spécialisées) | **~50–100 $/mois** | Latence plus faible, marchés secondaires (buteurs, props, plus de bookmakers FR) | Pertinent uniquement pour un volume élevé avant limitation des comptes ANJ. |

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
