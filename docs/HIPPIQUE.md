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

### Simulation de la stratégie value (+8 % d'EV minimale)

- **Paris déclenchés à +8 % d'EV** : **0 pari** sur 1 259 courses OOS (et seulement **1 pari** à +3 %).
- Pourquoi ? Le biais favori-outsider mesuré ($\alpha \approx 1{,}06$) et le mouvement de cote ($\beta \approx +0{,}04$) sont bien réels dans le sens attendu par la littérature académique, mais **bien trop faibles pour compenser les 15,55 % de prélèvement mutuel**.

---

## 4. Limites & verdict honnête

1. **Verdict** : sur des données publiques simples (cotes, tendance, taux de victoire), **le Simple Gagnant PMU n'est PAS battable mécaniquement**. Aucune tranche de cote n'affiche de ROI positif, et les gros outsiders ($\ge 25/1$) perdent près de 40 centimes par euro misé.
2. **Biais d'exécution supplémentaire** : même si un modèle plus riche trouvait un léger avantage sur les cotes de clôture, en conditions réelles il faut miser avant le départ, donc subir l'érosion des cotes en fin de collecte.
3. **Ce qu'il faudrait pour espérer un edge au turf** : des données propriétaires fines (chronos sectionnels, ferrure/déferrage détaillé, état de piste mesuré, modèles de classements par hippodrome/corde/driver) ciblant des masses secondaires ou des reports de cagnottes — un projet de recherche à part entière, hors de portée d'un simple modèle marché.
4. **Recommandation pratique** : utilisez l'onglet **Hippique** de EdgeFR comme **observatoire transparent** (programme du jour, probabilités normalisées, mesure du prélèvement et du biais), et **concentrez votre bankroll de value betting sur les paris sportifs à cote fixe** (Winamax, Betclic, Unibet, PMU Sport, NetBet) contre référence Pinnacle.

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
