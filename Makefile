.PHONY: install dev api web worker test check contract migrate audit

install:
	python3 -m venv .venv
	.venv/bin/pip install -r requirements.lock -e ".[dev]"
	cd apps/web && npm ci

api:
	.venv/bin/uvicorn apps.api.main:app --reload --host 127.0.0.1 --port 8000

web:
	cd apps/web && npm run dev

worker:
	.venv/bin/celery -A apps.worker.celery_app worker --loglevel=INFO

dev:
	./start-local.sh

test:
	.venv/bin/pytest
	cd apps/web && npm run test

contract:
	.venv/bin/python -m scripts.export_openapi
	cd apps/web && npm run generate:api

check:
	.venv/bin/ruff check backend apps tests
	.venv/bin/mypy backend apps
	.venv/bin/pytest
	cd apps/web && npm run test
	cd apps/web && npm run build

migrate:
	.venv/bin/python -m alembic upgrade head

audit:
	.venv/bin/python -m scripts.audit_data
