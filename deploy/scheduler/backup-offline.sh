#!/usr/bin/env bash
set -euo pipefail

ROOT=${QSERVE_DEPLOY_DIR:-$(cd "$(dirname "$0")/.." && pwd)}
ENV_FILE=${QSERVE_ENV_FILE:-"$ROOT/.env"}

if [[ ${QSERVE_SCHEDULER_APPROVED:-} != OFFLINE || ${QSERVE_BACKUP_CONFIRM:-} != OFFLINE ]]; then
  echo "Approved offline window and QSERVE_BACKUP_CONFIRM=OFFLINE are required" >&2
  exit 1
fi

compose() {
  docker compose --env-file "$ENV_FILE" "$@"
}

stopped=0
restart() {
  status=$?
  trap - EXIT
  if [[ $stopped -eq 1 ]]; then
    compose up -d api frontend proxy || true
  fi
  exit "$status"
}
trap restart EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

stopped=1
compose stop proxy frontend api
backup_output=$(compose run --rm --no-deps \
  -e QSERVE_MAINTENANCE_MODE=true \
  api python -m app.cli backup --kind backup)
printf '%s\n' "$backup_output"
backup_id=$(printf '%s' "$backup_output" | python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])')
compose run --rm --no-deps api python -m app.cli verify --id "$backup_id"
