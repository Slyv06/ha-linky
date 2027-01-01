# HA Linky — intégration Marketplace

![Logo](logo.png)

Intégration Home Assistant (2026.11+) qui synchronise les données de votre compteur **Linky** avec les **tableaux de bord Énergie** de Home Assistant, via [Conso API](https://conso.boris.sh/).

Cette intégration remplace l'app Docker `ha-linky` (conservée sur la branche `master`) : elle s'installe directement depuis **Paramètres → Marketplace → Add from link** avec `https://github.com/Slyv06/ha-linky` (lorsque cette branche est la branche par défaut) ou depuis un dépôt dédié.

## Prérequis

- Un compteur Linky et un espace client Enedis avec la **collecte horaire** activée
- Un **token Conso API** généré sur [conso.boris.sh](https://conso.boris.sh/)

## Installation

1. Dans Home Assistant : **Paramètres → Marketplace → ⋮ → Add from link**
2. Saisir l'URL du dépôt et ajouter
3. Ouvrir le dépôt, cliquer sur **Install**
4. Dans **Paramètres → Appareils et services → Ajouter une intégration**, choisir **Linky**

## Configuration

Renseignez :

| Champ | Description |
| --- | --- |
| `token` | Votre token Conso API |
| `prm` | Numéro de PRM (14 chiffres) autorisé par le token |
| `name` | Nom affiché dans le tableau de bord Énergie |
| `production` | Cocher pour un compteur en production |

Une entrée de configuration par couple `(PRM, consommation/production)`.

### Tarification (options)

Les options permettent d'éditer le nom, le token et les **règles de coût** sous forme de liste YAML, par exemple :

```yaml
- price: 0.21
  before: '06:30'
- price: 0.25
  after: '06:30'
  before: '22:00'
- price: 0.21
  after: '22:00'
```

Chaque règle contient soit `price` (€/kWh), soit `entity_id` (entité HA fournissant un prix variable), et optionnellement `prm`, `production`, `start_date`, `end_date`, ainsi que `after`, `before`, `weekday` (uniquement avec `price`).

Le coût est importé dans une statistique dédiée `<name> (costs)` en `€`, à sélectionner comme *entité de suivi des coûts totaux* dans la configuration Énergie.

## Fonctionnement

- **Première installation** : import jusqu'à 1 an d'historique (ou depuis un export CSV horaire Enedis `historique_conso_<PRM>*.csv` / `historique_prod_<PRM>*.csv` placé dans le dossier de configuration de HA).
- **Ensuite** : synchronisation deux fois par jour vers ~6h et ~9h (les données de la veille ne sont disponibles qu'à partir du lendemain matin).
- Les identifiants de statistiques (`linky:<PRM>`, `linky_prod:<PRM>`, `..._cost`) sont **identiques à ceux de l'app Docker** : les données et le tableau de bord Énergie existants sont conservés.

> Avant d'installer l'intégration, arrêtez l'app Docker et désactivez son démarrage automatique : les deux écrivent dans les mêmes statistiques.

## Services

Ces services sont réservés aux administrateurs.

- `ha_linky.sync` : déclenche une synchronisation (`entry_id` pour cibler un compteur). Avec `full: true`, les statistiques existantes sont **remplacées** par l'historique disponible (environ 1 an, ou l'export CSV) : les données plus anciennes sont supprimées
- `ha_linky.reset` : supprime les statistiques d'énergie et de coûts d'un compteur (ou de tous)

## Développement

Validations CI : `hacs/action@main` et `home-assistant/actions/hassfest@master`.
