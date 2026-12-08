# Stratégie de Value Betting en France (ANJ)

## 1. Le principe fondamental : « Sharp vs Soft »

Un pari possède de la **value** (espérance mathématique positive, `+EV`) lorsque la cote décimale $o$ proposée par un bookmaker dépasse l'inverse de la probabilité réelle $p$ de l'événement :

$$\text{EV} = p \times o - 1 > 0$$

La difficulté n'est pas la formule, mais l'estimation de $p$. Plutôt que d'inventer un modèle statistique artisanal (presque toujours moins précis que le marché sur les grands championnats), la méthode professionnelle **Sharp vs Soft** s'appuie sur l'asymétrie entre deux types d'opérateurs :

- **Bookmakers « sharp » (références)** : **Pinnacle** (et bourses de paris comme **Betfair Exchange**). Ils acceptent les parieurs professionnels avec de très hautes limites et prélèvent une marge très faible (~2 à 3 %). Leurs cotes, surtout à l'approche du coup d'envoi, constituent la meilleure estimation publique de la vraie probabilité. *Pinnacle n'est pas agréé en France : on ne parie jamais dessus, on l'utilise uniquement comme thermomètre.*
- **Bookmakers « soft » agréés ANJ (cibles en France)** : **Winamax**, **Betclic**, **Unibet**, **PMU Sport**, **NetBet**. Ils prélèvent une marge plus élevée (~6 à 11 %), mais ajustent leurs cotes plus lentement lorsqu'une information tombe (blessure, composition, flux pro sur l'Asie/Pinnacle). Pendant quelques minutes ou quelques heures, une cote française reste trop haute : c'est une **value bet**.

---

## 2. Retirer la marge (« dévig ») sans biais

La somme des probabilités implicites $\sum (1/o_i)$ dépasse toujours $1$ (c'est l'overround, ou marge). Le moteur implémente les **4 méthodes de référence** (`valuebet/devig.py`) :

1. **Multiplicative** : divise proportionnellement par la somme. Simple, mais sous-estime légèrement les favoris et surestime les outsiders.
2. **Additive** : retire la même constante à chaque issue (repli multiplicatif si une probabilité deviendrait négative).
3. **Power (méthode principale)** : cherche l'exposant $k > 1$ tel que $\sum (1/o_i)^k = 1$. Corrige efficacement le biais favori-outsider sans jamais produire de probabilité négative.
4. **Shin (1993)** : modèle économique supposant une fraction $z$ de parieurs initiés. Référence académique pour le football 1N2.

**Contrôle de robustesse (`robust`)** : le moteur calcule l'EV avec les 4 méthodes simultanément. Une opportunité est marquée **robuste** uniquement si elle reste rentable sous les 4 méthodes.

---

## 3. Garde-fous anti-pièges (`valuebet/engine.py`)

En value betting automatisé, les faux positifs coûtent cher. Le moteur applique 8 filtres stricts :

| Garde-fou | Règle par défaut | Pourquoi |
| --- | --- | --- |
| Plage EV | `2 % ≤ EV ≤ 25 %` | Au-delà de `+25 %`, il s'agit presque toujours d'une cote périmée, d'une inversion de joueurs ou d'une erreur palpable (annulable par le bookmaker). Classé **suspect**, mise forcée à `0 €`, aucune alerte envoyée. |
| Détection d'outlier | Cote > `1,3 × médiane` des autres ANJ (si EV > 10 %) | Repère une cote isolée probablement figée sur le flux. |
| Marge référence max | `≤ 7 %` | Si Pinnacle lui-même applique une marge large (marché illiquide), sa probabilité juste est trop bruitée. |
| Fraîcheur des cotes | Référence `< 30 min`, cible `< 30 min` | Empêche de comparer une cote fraîche à un prix obsolète. |
| Intégrité 1N2 | Rejette une référence 2 issues sur un match 3 issues | Évite de comparer un *Draw No Bet* avec un *1N2*. |
| Référence secondaire | Seuil EV relevé à `+3,5 %` sans Pinnacle | Une bourse seule est parfois moins liquide en pré-match. |
| Plage de cotes | `1,30 ≤ cote ≤ 8,00` | Les cotes > 8 ont une variance extrême et déclenchent plus vite les limites de compte. |
| Fenêtre horaire | `2 min` à `72 h` avant le coup d'envoi | Plus le match approche, plus Pinnacle est précis (`near_kickoff` < 3 h = bonus de score). |

---

## 4. Gestion de bankroll : Kelly fractionné (`valuebet/staking.py`)

La fraction de Kelly optimale théorique vaut :

$$f^* = \frac{p \cdot o - 1}{o - 1}$$

En pratique, $p$ est estimée avec une marge d'erreur : jouer Kelly plein mène à des drawdowns violents. **EdgeFR** applique par défaut :
- **1/4 Kelly** ($0{,}25 \times f^*$) : conserve ~75 % du taux de croissance théorique en divisant la variance par ~16 ;
- **Plafond strict à 2 % de la bankroll par pari** ;
- **Arrondi à 0,50 €** (en pratique, sur les sites FR, arrondissez volontairement à l'euro ou aux 5 € près).

---

## 5. La CLV : seul juge de paix à court terme

Sur 100 paris à cote moyenne `2,30` avec `+5 %` d'EV réelle, la probabilité de finir dans le rouge uniquement par malchance dépasse **25 %**. Le profit réalisé à court terme est donc très bruité.

En revanche, la **Closing Line Value (CLV)** — qui compare la cote que vous avez prise à la cote juste de Pinnacle juste avant le coup d'envoi — converge beaucoup plus vite. **EdgeFR** met automatiquement à jour la dernière cote juste avant chaque départ (`valuebet/tracker.py`) et calcule votre CLV moyenne et votre pourcentage de paris battant la clôture.

---

## 6. Réalité pratique en France : les limitations de comptes

C'est le sujet que les vendeurs de rêves cachent toujours : **les bookmakers soft agréés ANJ limitent les mises des parieurs qui battent régulièrement la cote de clôture** (parfois après quelques centaines ou milliers d'euros de gains).

Bonnes pratiques pour prolonger la durée de vie de vos comptes :
1. **Ouvrez 4 à 5 comptes ANJ** (Winamax, Betclic, Unibet, PMU Sport, NetBet) pour répartir votre volume et capter plus d'opportunités.
2. **Arrondissez vos mises** (`15 €`, `20 €`, `25 €`) plutôt que de miser `17,43 €`.
3. **Privilégiez les grandes compétitions** (Ligue 1, Premier League, Ligue des Champions, NBA, ATP/WTA) où les limites sont élevées et la détection plus tardive.
4. **Ne jouez pas les erreurs manifestes** (les « suspects ») : elles déclenchent immédiatement une revue manuelle du compte.
5. **Respectez strictement les règles ANJ** : jeu réservé aux majeurs (+18), un seul compte par personne, bankroll dédiée que vous pouvez vous permettre de perdre. Aide : **Joueurs Info Service — 09 74 75 13 13**.
