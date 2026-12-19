# Déploiement live sur VPS

Le paper peut rester sur GitHub Actions. Le live doit tourner sur une machine
avec **IP fixe**, disque persistant et scheduler fiable. Un VPS 1 vCPU / 1 Go
suffit pour une stratégie journalière.

## 1. Utilisateur et code

```bash
sudo useradd --system --create-home --shell /usr/sbin/nologin meridian
sudo mkdir -p /opt/meridian
sudo chown -R meridian:meridian /opt/meridian

sudo -u meridian git clone https://github.com/adamsrolanda7-cpu/meridian.git /opt/meridian
cd /opt/meridian
sudo -u meridian python3 -m venv .venv
sudo -u meridian .venv/bin/python -m pip install --upgrade pip
sudo -u meridian .venv/bin/pip install -e ".[live]"
```

## 2. Connexion exchange

```bash
sudo -u meridian /opt/meridian/.venv/bin/python -m meridian connect \
  --env-file /opt/meridian/.env.live
```

Commencer par le **testnet**. Vérifier :

```bash
cd /opt/meridian
sudo -u meridian env MERIDIAN_ENV_FILE=/opt/meridian/.env.live \
  .venv/bin/python -m meridian doctor --env-file /opt/meridian/.env.live
```

`doctor` doit être `OK` ou `WARN`, jamais `FAIL`.

## 3. Test manuel

```bash
cd /opt/meridian
sudo -u meridian env MERIDIAN_LIVE_CONFIRM=YES \
  scripts/live.sh
```

Sans `--mainnet`, le script utilise le testnet de `.env.live`. Pour un premier
essai mainnet, avec des plafonds très bas :

```bash
sudo -u meridian env MERIDIAN_LIVE_CONFIRM=YES \
  scripts/live.sh --mainnet
```

## 4. Timer systemd

Adapter les chemins si le repo n'est pas dans `/opt/meridian`.

```bash
sudo cp /opt/meridian/deploy/meridian-live.service /etc/systemd/system/
sudo cp /opt/meridian/deploy/meridian-live.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now meridian-live.timer
```

Vérifications :

```bash
systemctl list-timers meridian-live.timer
journalctl -u meridian-live.service -n 100 --no-pager
```

Le service arme `MERIDIAN_LIVE_CONFIRM=YES` uniquement pour le chemin planifié.
Les commandes manuelles restent en `NO` dans `.env.live`.

## 5. Sécurité

- Sous-compte dédié, clé API **sans retrait**, trading spot uniquement.
- IP allowlist de la clé = IP fixe du VPS.
- 2FA sur l'exchange, mot de passe unique, sauvegardes chiffrées.
- `.env.live` en `chmod 600`, jamais dans git.
- Ne pas ouvrir de port applicatif : le bot n'écoute sur rien.
- Alertes Telegram : `python -m meridian notify --test`.
- Sauvegarder `runs/live/` (état + journal) et tester une restauration.

## 6. Arrêt

```bash
sudo systemctl disable --now meridian-live.timer
```

Puis, sur l'exchange : révoquer la clé API, annuler les ordres ouverts, et
vendre manuellement si nécessaire. Voir `docs/LIVE_OPERATIONS.md`.
