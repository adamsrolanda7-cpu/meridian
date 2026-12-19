#!/usr/bin/env bash
# Meridian — séance live avec verrou, diagnostic et notifications.
#
# Le mode réel reste opt-in : ce script exige MERIDIAN_LIVE_CONFIRM=YES.
# Il ne force pas le mainnet ; l'appelant doit passer --mainnet.
#
# Usage :
#   MERIDIAN_LIVE_CONFIRM=YES scripts/live.sh              # testnet
#   MERIDIAN_LIVE_CONFIRM=YES scripts/live.sh --mainnet    # mainnet
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

ENV_FILE="${MERIDIAN_ENV_FILE:-$ROOT/.env.live}"
export MERIDIAN_ENV_FILE="$ENV_FILE"
PYTHON="${PYTHON:-python3}"

if [[ "${MERIDIAN_LIVE_CONFIRM:-}" != "YES" ]]; then
  echo "Refus : exporte MERIDIAN_LIVE_CONFIRM=YES après avoir relu la checklist." >&2
  exit 2
fi

if [[ ! -f "$ENV_FILE" ]]; then
  echo "Refus : $ENV_FILE est absent. Lance d'abord :" >&2
  echo "  $PYTHON -m meridian connect --env-file $ENV_FILE" >&2
  exit 2
fi

mkdir -p runs
exec 9>runs/live.lock
if ! flock -n 9; then
  echo "Un run live est déjà en cours ; rien à faire."
  exit 0
fi

echo "=== $(date -u +%FT%TZ) diagnostic live ==="
"$PYTHON" -m meridian doctor --env-file "$ENV_FILE" --online

echo "=== $(date -u +%FT%TZ) exécution live ==="
"$PYTHON" -m meridian trade --env-file "$ENV_FILE" --execute --confirm "$@"

echo "=== fin $(date -u +%FT%TZ) ==="
