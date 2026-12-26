BACKEND_ENV ?= /tmp/qserve-venv
BACKEND_UV = UV_PROJECT_ENVIRONMENT=$(BACKEND_ENV) uv run --project backend --frozen

setup-backend:
	uv lock --project backend
	UV_PROJECT_ENVIRONMENT=$(BACKEND_ENV) uv sync --project backend --frozen --extra dev

setup-frontend:
	npm --prefix frontend ci

test-backend:
	$(BACKEND_UV) pytest backend/tests

lint-backend:
	$(BACKEND_UV) ruff check backend/app backend/tests backend/migrations backend/loadtest --output-format concise
	$(BACKEND_UV) mypy --config-file backend/pyproject.toml backend/app --no-error-summary

audit-backend:
	$(BACKEND_UV) pip-audit --progress-spinner off --ignore-vuln CVE-2026-137940

test-frontend:
	npm --prefix frontend run typecheck
	npm --prefix frontend run test:run
	npm --prefix frontend run build
	npm --prefix frontend audit --audit-level=moderate

test-acceptance-differential:
	cd frontend && $(BACKEND_ENV)/bin/python tests/differential/run.py

test-e2e:
	PYTHON_BIN=$(BACKEND_ENV)/bin/python npm --prefix frontend run test:e2e

test-android:
	npm --prefix frontend run build
	npm --prefix frontend exec -- cap sync android
	cd frontend/android && ./gradlew assembleRelease

migrate:
	cd backend && UV_PROJECT_ENVIRONMENT=$(BACKEND_ENV) uv run --frozen alembic -c alembic.ini upgrade head

bootstrap:
	cd backend && UV_PROJECT_ENVIRONMENT=$(BACKEND_ENV) uv run --frozen python -m app.bootstrap

backup-offline:
	@test "$$QSERVE_BACKUP_CONFIRM" = "OFFLINE" || { echo "Stop QServe and set QSERVE_BACKUP_CONFIRM=OFFLINE"; exit 1; }
	cd backend && QSERVE_MAINTENANCE_MODE=true UV_PROJECT_ENVIRONMENT=$(BACKEND_ENV) uv run --frozen python -m app.cli backup --kind backup

verify-backup:
	@test -n "$(ID)" || { echo "Set ID to the backup UUID"; exit 1; }
	cd backend && UV_PROJECT_ENVIRONMENT=$(BACKEND_ENV) uv run --frozen python -m app.cli verify --id "$(ID)"

test: test-backend lint-backend audit-backend test-frontend test-acceptance-differential

ci: test test-e2e
