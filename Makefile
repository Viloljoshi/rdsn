SHELL := /bin/bash
COMPOSE_PROJECT_NAME ?= dicom-platform
export COMPOSE_PROJECT_NAME

.PHONY: help up down destroy demo-reset logs test migrate lint

# Default target
.DEFAULT_GOAL := help

## help: Print this help message
help:
	@echo "DICOM Platform — Developer Makefile"
	@echo ""
	@echo "Usage: make <target> [option=value]"
	@echo ""
	@grep -E '^## ' $(MAKEFILE_LIST) | sed 's/## /  /' | column -t -s ':'

## up: Start all services in detached mode (builds gateway image if needed)
up:
	DOCKER_BUILDKIT=1 docker compose up -d --build

## down: Stop and remove containers (volumes are preserved)
down:
	docker compose down

## destroy: Stop containers AND delete all volumes (DATA LOSS — use with care)
destroy:
	@[ "$${FORCE}" = "1" ] || \
		(read -p "This destroys ALL data volumes. Continue? [y/N] " ans && [ "$$ans" = "y" ]) || \
		(echo "Aborted." && exit 1)
	docker compose down -v

## demo-reset: Destroy all volumes and bring the full stack up clean (pre-demo prep)
demo-reset:
	FORCE=1 $(MAKE) destroy
	$(MAKE) up

## logs: Tail logs for all services (use `make logs service=gateway` for one)
logs:
	docker compose logs -f $(service)

## test: Run the full test suite (each service in its own pytest session to avoid app-package namespace collisions)
test:
	uv run pytest packages/ -v
	uv run pytest services/auth -v
	uv run pytest services/gateway -v
	uv run pytest services/dicom_scp -v
	uv run pytest services/anon_engine -v
	uv run pytest services/secure_ledger -v
	uv run pytest services/restore_engine -v
	uv run pytest services/audit_log -v
	uv run pytest services/pacs_simulator -v

## migrate: Placeholder — Alembic migrations are Phase 2 scope
migrate:
	@echo "No migrations yet — run Alembic from each service directory."
	@echo "This target will be populated in Phase 2 (Auth & Gateway Core)."

## lint: Run ruff + mypy across the workspace
lint:
	uv run ruff check .
	uv run mypy packages/ services/
