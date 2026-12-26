#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
PYTHON_BIN=${PYTHON_BIN:-python}
E2E_TMP=$(mktemp -d)
export QSERVE_ENVIRONMENT=testing
export QSERVE_DATABASE_URL="sqlite:///$E2E_TMP/e2e.db"
export QSERVE_STORAGE_PATH="$E2E_TMP/storage"
export QSERVE_AUTO_CREATE_TABLES=true
export QSERVE_SIGNING_PRIVATE_KEY=$($PYTHON_BIN -c 'import base64; print(base64.b64encode(bytes(range(32))).decode())')
export QSERVE_BACKUP_ENCRYPTION_KEY=$($PYTHON_BIN -c 'import base64; print(base64.b64encode(bytes(range(32, 64))).decode())')
export QSERVE_E2E_PASSWORD=${QSERVE_E2E_PASSWORD:-E2E-StrongPassword123!}
export QSERVE_PUBLIC_BASE_URL=http://127.0.0.1:8000
export QSERVE_CORS_ORIGINS='["http://127.0.0.1:4173","http://localhost:4173"]'
export QSERVE_RATE_LIMIT_LOGIN=1000
export QSERVE_RATE_LIMIT_REFRESH=1000
export QSERVE_RATE_LIMIT_SYNC=10000
export QSERVE_RATE_LIMIT_SENSITIVE=1000
export QSERVE_DOCS_ENABLED=false
export PYTHONPATH="$ROOT/backend${PYTHONPATH:+:$PYTHONPATH}"
cd "$ROOT/backend"
$PYTHON_BIN tests/e2e_seed.py
exec $PYTHON_BIN -m uvicorn app.main:app --host 127.0.0.1 --port 8000
