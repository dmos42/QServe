BACKEND_ENV ?= /tmp/qserve-venv

setup-backend:
	uv lock --project backend
	UV_PROJECT_ENVIRONMENT=$(BACKEND_ENV) uv sync --project backend --frozen --extra dev

setup-frontend:
	npm --prefix frontend ci

test-backend:
	UV_PROJECT_ENVIRONMENT=$(BACKEND_ENV) uv run --project backend --frozen pytest backend/tests

lint-backend:
	UV_PROJECT_ENVIRONMENT=$(BACKEND_ENV) uv run --project backend --frozen ruff check backend/app backend/tests backend/migrations
	UV_PROJECT_ENVIRONMENT=$(BACKEND_ENV) uv run --project backend --frozen mypy --config-file backend/pyproject.toml backend/app

test-frontend:
	npm --prefix frontend run test:run
	npm --prefix frontend run typecheck
	npm --prefix frontend run build

test: test-backend test-frontend
