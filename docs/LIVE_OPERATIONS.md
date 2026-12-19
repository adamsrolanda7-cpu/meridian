# Opérations live — runbook

Meridian live est conçu pour une stratégie **journalière**. Le run planifié
tourne après la clôture UTC (00:00), en général à 00:35 UTC. Il n'y a pas de
processus permanent : chaque exécution est un job ponctuel lancé par cron, un
planificateur local ou `scripts/live.sh`.

## Fichiers critiques

| Fichier | Rôle |
|---|---|
| `.env.live` | clés API, exchange, plafonds, `MERIDIAN_LIVE_CONFIRM` |
| `runs/live/state.json` | dernière bougie exécutée, equity, turnover, ordres |
| `runs/live/plan.json` | dernier plan calculé (dry-run ou exécuté) |
| `runs/live/journal.jsonl` | journal append-only : `intent`, `sent`, `failed`, `recovered`, `done`, `repair` |
| `runs/live.lock` | verrou single-writer |

## Run normal

1. `doctor` vérifie le fichier, les permissions, les clés, les plafonds,
   l'état live et les intentions en attente.
2. `trade` calcule le signal sur la dernière bougie clôturée.
3. Pour chaque ordre, le journal écrit d'abord `intent`, puis `sent` après
   réponse de l'exchange, puis `done` après sauvegarde de l'état.
4. Le clientOrderId est déterministe : `MRD-<bougie>-<actif>-<sens>`.
5. Un rerun de la même bougie est refusé par la garde `last_bar`.

## Incident 1 — intention non résolue

Symptôme : `doctor` affiche `FAIL intentions`, ou `trade` refuse de démarrer.

```bash
export MERIDIAN_ENV_FILE=.env.live
python3 -m meridian reconcile            # liste les intentions
python3 -m meridian reconcile --online   # interroge l'exchange en lecture seule
```

- Si l'ordre est retrouvé : il est marqué `recovered`.
- S'il n'est pas retrouvé : vérifier **à la main** sur l'exchange (historique
  des ordres, soldes). Ne jamais accepter sans preuve.

Après vérification :

```bash
python3 -m meridian reconcile --accept <clientOrderId> --yes   # ordre bien envoyé
python3 -m meridian reconcile --fail <clientOrderId> --yes     # ordre jamais envoyé
python3 -m meridian reconcile --repair-state                   # recalcule last_bar/turnover
```

`--repair-state` ne corrige pas les soldes ni les positions. Il empêche
seulement un rerun de la même bougie. Vérifier le compte avant de relancer.

## Incident 2 — crash après envoi

Symptôme : `trade` refuse avec « traces d'exécution existent pour la bougie »
ou « bougie déjà exécutée ».

1. Ne pas supprimer `state.json` ni le journal.
2. Vérifier les ordres et les soldes sur l'exchange.
3. `reconcile --online` puis `reconcile --repair-state`.
4. Relancer `doctor` et `trade`.

## Incident 3 — ordre resté ouvert

Le préflight bloque si un ordre `MRD-*` est encore ouvert. Annuler l'ordre
sur l'exchange ou le laisser se remplir, puis vérifier les soldes. Ne pas
lancer un nouveau rééquilibrage tant que l'ordre n'est pas résolu.

## Incident 4 — clé API compromise

1. Révoquer la clé sur l'exchange immédiatement.
2. Annuler tous les ordres ouverts.
3. Vérifier les soldes et les retraits (la clé ne doit pas avoir ce droit).
4. Déplacer les fonds si nécessaire.
5. Créer une nouvelle clé, refaire `connect`, puis `doctor`.
6. Archiver le journal et noter l'incident.

## Incident 5 — exchange indisponible

Ne pas boucler sur les retries. Le job échoue, l'alerte part. Vérifier le
statut de l'exchange, les limites API et la connexion réseau. Relancer
manuellement quand l'exchange répond, après `doctor --online`.

## Incident 6 — données périmées

`trade` refuse si les données sont trop anciennes. Lancer :

```bash
python3 -m meridian download --force
python3 -m meridian doctor
```

Ne jamais trader sur des données synthétiques ou un cache incomplet.

## Limites connues

- Les stops sont évalués sur les clôtures journalières par le processus
  local. Si le job ne tourne pas, il n'y a pas de stop exchange.
- Les fills partiels, ordres orphelins et rejets partiels ne sont pas
  réconciliés automatiquement. Le préflight bloque les ordres ouverts, mais
  une vérification humaine reste nécessaire.
- Le prix du plan est le dernier ticker ; le prix d'exécution peut différer.
- Aucun système ne garantit « exactement une fois » à travers un crash
  réseau. Le journal, le clientOrderId et la réconciliation réduisent le
  risque ; ils ne le suppriment pas.
- Le mode réel ne connaît pas la fiscalité ni les restrictions locales.

## Kill switch

1. Désactiver le planificateur (cron, timer local ou lancement manuel).
2. Révoquer la clé API sur l'exchange.
3. Annuler les ordres ouverts, et vendre manuellement si nécessaire.
4. Ne réarmer qu'après avoir compris l'incident.

## Tests à faire en testnet

- `kill -9` pendant un run, puis `reconcile`.
- coupure réseau après l'envoi, puis `reconcile --online`.
- ordre limite laissé ouvert, puis préflight.
- état `state.json` restauré depuis une sauvegarde.
- clé API révoquée, puis `doctor --online`.
- données volontairement périmées, puis `trade`.
