#!/usr/bin/env bash
set -euo pipefail

ROOT=${QSERVE_DEPLOY_DIR:-$(cd "$(dirname "$0")/.." && pwd)}
ENV_FILE=${QSERVE_ENV_FILE:-"$ROOT/.env"}

if [[ ${QSERVE_ALERT_SCHEDULER_APPROVED:-} != YES ]]; then
  echo "QSERVE_ALERT_SCHEDULER_APPROVED=YES is required" >&2
  exit 1
fi

compose() {
  docker compose --env-file "$ENV_FILE" "$@"
}

if ! compose ps --status running --services | grep -qx api; then
  echo "API is not running; alert evaluation was not attempted" >&2
  exit 1
fi

compose exec -T api python -m app.cli evaluate-alerts --days "${QSERVE_ALERT_DAYS:-30}"
