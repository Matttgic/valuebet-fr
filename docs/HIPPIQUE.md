# Module Hippique (PMU) — Étude Quantitative & Verdict Honnête

## 1. Pourquoi le turf en France est fondamentalement différent du sport

En France, les paris hippiques agréés ANJ (PMU, ZEturf, Genybet, Betclic Turf…) fonctionnent **exclusivement en pari mutuel** : vous ne jouez pas contre la cote fixe d'un bookmaker qui peut être « en retard » par rapport à un marché sharp comme Pinnacle, mais contre la masse des autres parieurs réunis dans un même pot.

Trois conséquences majeures :
1. **Prélèvement élevé (takeout)** : en Simple Gagnant, le PMU prélève environ **15,5 %** des enjeux (mesuré à **15,55 %** en moyenne sur notre échantillon). Sur les paris combinés (Couplé, Trio, Tiercé, Quinté+), le prélèvement grimpe souvent entre 20 % et 30 %+.
2. **Cote finale inconnue avant le départ** : même si un cheval affiche `8/1` vingt minutes avant le départ, il peut clôturer à `5,5/1` si de gros enjeux tombent dans les deux dernières minutes.
3. **Absence de bookmaker « sharp » de référence** : impossible d'appliquer directement la méthode *sharp vs soft* du sport (Pinnacle vs Winamax). Il faut bâtir un modèle probabiliste propre et espérer battre l'efficience collective de la masse **d'au moins +16 %**.

---

## 2. Le modèle implémenté (`valuebet/turf/model.py`)

Pour chaque course comportant au moins 4 partants cotés, on part des probabilités implicites normalisées du marché :

$$q_i = \frac{1 / o_i}{\sum_j 1 / o_j}$$

On calibre ensuite un **logit conditionnel (McFadden / Plackett-Luce)** estimant la probabilité de victoire $p_i$ de chaque partant :

$$p_i = \frac{\exp\big(\alpha \ln q_i + \beta \ln(o_{\text{ref},i} / o_{\text{live},i}) + \gamma \tilde{w}_i\big)}{\sum_j \exp\big(\alpha \ln q_j + \beta \ln(o_{\text{ref},j} / o_{\text{live},j}) + \gamma \tilde{w}_j\big)}$$

- **$\alpha$** : mesure le **biais favori-outsider** ($\alpha > 1$ signifie que les favoris gagnent plus souvent et les outsiders moins souvent que ne l'indique le marché brut).
- **$\beta$** : mesure le pouvoir prédictif de **l'argent tardif** (baisse de cote entre le rapport de référence antérieur et le rapport direct).
- **$\gamma$** : mesure l'information résiduelle de la **forme historique** (taux de victoire carrière lissé bayésien, centré par course).

L'estimation est réalisée par **maximum de vraisemblance pénalisé (L2)** via Newton-Raphson exact en pur Python, et évaluée en **walk-forward chronologique strict** : les prédictions d'une journée $d$ utilisent uniquement des paramètres calibrés sur les journées strictement antérieures ($< d$), sans aucune fuite de données.

---

## 3. Résultats réels du backtest PMU (octobre – décembre 2026)

Backtest exécuté sur **40 jours consécutifs d'hippodromes français** via l'API PMU réelle :
- **Période complète** : `2026-10-29 → 2026-12-07` (**1 655 courses** valides)
- **Période hors-échantillon (OOS)** : `2026-11-08 → 2026-12-07` (**1 259 courses**, **15 115 partants**)
- **Prélèvement moyen PMU mesuré** : **15,55 %**
- **Paramètres calibrés** : $\alpha = 1{,}0634$, $\beta = +0{,}0373$, $\gamma = +0{,}3799$

### Précision probabiliste hors-échantillon (plus bas = meilleur)

| Modèle | Log-Loss (OOS) | Brier Score (OOS) |
| --- | ---: | ---: |
| Marché PMU brut normalisé ($q_i$) | **1,98896** | **0,81845** |
| Modèle logit calibré ($\alpha, \beta, \gamma$) | 1,98918 | 0,81931 |

### Biais favori-outsider réel mesuré sur les 15 115 partants PMU

| Tranche de cote | Partants ($n$) | Taux victoire réel | Proba implicite norm. | ROI à mise fixe (1u) |
| --- | ---: | ---: | ---: | ---: |
| **1 – 3** | 619 | 35,3 % | 37,5 % | **−20,5 %** |
| **3 – 6** | 2 119 | 21,5 % | 19,8 % | **−8,0 %** |
| **6 – 12** | 3 189 | 10,2 % | 10,3 % | **−16,5 %** |
| **12 – 25** | 3 543 | 5,3 % | 5,2 % | **−13,6 %** |
| **25+** | 5 645 | 1,26 % | 1,71 % | **−39,8 %** |

### Simulation réelle hors-échantillon (1u par course, 2026-11-08 → 2026-12-07)

| Règle testée (OOS strict) | Paris simulés | Réussite | Cote moy. | Profit (1u) | ROI OOS | Max DD |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| **Modèle + Steam ≥ 1,35 (cotes 2,5–10)** *(stratégie simulée)* | **719** | **22,2 %** | **4,99** | **−14,35u** | **−2,00 %** | −62,25u |
| Steam ≥ 1,50 + modèle (2,5–10) | 578 | 21,8 % | 5,02 | −0,30u | **−0,05 %** | −54,20u |
| Steam ≥ 1,20 + modèle (2,5–10) | 844 | 22,5 % | 4,94 | −20,85u | −2,47 % | −68,05u |
| Avantage modèle $p/q \ge +5\%$ (2–12) | 802 | 27,1 % | 3,71 | −78,30u | −9,76 % | −102,50u |
| EV nette $\ge +8\%$ (seuil strict) | 0 | — | — | 0,00u | — | 0,00u |
| *Benchmark : 1er favori de chaque course* | *1 259* | *29,3 %* | *3,13* | *−204,30u* | ***−16,23 %*** | *−209,60u* |

- **Enseignement majeur** : la stratégie **Modèle + Steam** surperforme nettement le jeu naïf sur les favoris (**+14,2 points de ROI** : `−2,00 %` contre `−16,23 %`), et `Steam ≥ 1,50` frôle même l'équilibre (`−0,05 %`) malgré les **15,55 %** de prélèvement mutuel.
- **Mais le verdict reste strictement honnête** : même cette sélection active reste **légèrement négative** (`−2,00 %`, $z = -0,28$) ET repose en backtest sur le rapport de clôture (`dernierRapportDirect`), qui est inconnu au moment de valider un ticket au pari mutuel.

---

## 4. Limites & verdict honnête

1. **Verdict** : sur des données publiques simples (cotes, tendance, taux de victoire), **le Simple Gagnant PMU n'est PAS rentable en argent réel**. Le signal *Modèle + Steam* réduit drastiquement la perte (de `−16,2 %` à `−2,0 %`), mais ne surmonte pas les `15,55 %` de prélèvement mutuel.
2. **Biais d'exécution supplémentaire** : le backtest observe le rapport de clôture ; en conditions réelles il faut miser avant le départ, donc subir l'érosion des cotes en fin de collecte.
3. **Ce qu'il faudrait pour espérer un edge au turf** : des données propriétaires fines (chronos sectionnels, ferrure/déferrage détaillé, état de piste mesuré, modèles de classements par hippodrome/corde/driver) ciblant des masses secondaires ou des reports de cagnottes — un projet de recherche à part entière.
4. **Recommandation pratique** : l'onglet **Hippique** de EdgeFR simule automatiquement la stratégie *Modèle + Steam* sur les courses du jour (avec **0u conseillé en réel** tant que le ROI OOS reste ≤ 0), mais **concentrez votre bankroll réelle sur les paris sportifs à cote fixe** contre référence Pinnacle.

---

## 5. Commandes

```bash
# Relancer le backtest walk-forward sur N jours réels PMU (avec cache disque .cache/pmu)
python3 -m valuebet.turf backtest --days 40 --france-only

# Scanner le programme du jour et produire web/data/turf.json
python3 -m valuebet.turf scan --date today --out web/data/turf.json

# Lancer la suite de tests unitaires 100 % hors-ligne
python3 -m pytest tests/turf -q
```
