# Developer entry points. `make help` lists everything.
#
# CI runs exactly these targets, so a green `make check` locally means a green pipeline.

.DEFAULT_GOAL := help
SHELL := /bin/bash

VENV    := .venv
PY      := $(VENV)/bin/python
PIP     := $(VENV)/bin/pip
COMPOSE := docker compose

.PHONY: help
help: ## Show this help
	@grep -hE '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

# ---------------------------------------------------------------------------
# Setup
# ---------------------------------------------------------------------------
$(VENV)/bin/activate: backend/requirements-dev.txt
	python3 -m venv $(VENV)
	$(PIP) install --upgrade pip
	$(PIP) install -r backend/requirements-dev.txt
	@touch $(VENV)/bin/activate

.PHONY: install
install: $(VENV)/bin/activate ## Create the venv and install dev dependencies
	$(PIP) install pre-commit
	$(VENV)/bin/pre-commit install

# ---------------------------------------------------------------------------
# Quality gates
# ---------------------------------------------------------------------------
.PHONY: lint
lint: $(VENV)/bin/activate ## Lint (ruff)
	$(VENV)/bin/ruff check backend tests

.PHONY: format
format: $(VENV)/bin/activate ## Auto-format and auto-fix (ruff)
	$(VENV)/bin/ruff format backend tests
	$(VENV)/bin/ruff check --fix backend tests

.PHONY: typecheck
typecheck: $(VENV)/bin/activate ## Static type check (mypy)
	$(VENV)/bin/mypy

# Tests run inside the `dev` image stage, not the host venv: it has the same Python
# and the same pinned dependencies as production. (The host may not even have a
# compatible interpreter — pinned SQLAlchemy does not import on Python 3.14.)
.PHONY: test
test: ## Run unit tests in a production-identical image
	$(COMPOSE) run --rm tests tests/unit -q

.PHONY: test-all
test-all: ## Run every test, including those needing Postgres
	$(COMPOSE) run --rm tests tests -q

.PHONY: coverage
coverage: ## Run tests with a coverage report
	$(COMPOSE) run --rm tests tests --cov --cov-report=term-missing --cov-report=xml

.PHONY: check
check: lint typecheck test ## Everything CI runs

# ---------------------------------------------------------------------------
# Stack
# ---------------------------------------------------------------------------
.PHONY: up
up: ## Build and start the whole stack
	$(COMPOSE) up -d --build

.PHONY: down
down: ## Stop the stack (keeps volumes/data)
	$(COMPOSE) down

.PHONY: clean
clean: ## Stop the stack and DELETE all data volumes
	$(COMPOSE) down -v

.PHONY: logs
logs: ## Tail logs from every service
	$(COMPOSE) logs -f

.PHONY: ps
ps: ## Show service status
	$(COMPOSE) ps

.PHONY: migrate
migrate: ## Apply database migrations
	$(COMPOSE) exec api alembic upgrade head

.PHONY: shell
shell: ## psql shell on the platform database
	$(COMPOSE) exec postgres psql -U nsmp -d nsmp

.PHONY: sync
sync: ## Trigger a full pipeline run (needs NSMP_TOKEN)
	@test -n "$$NSMP_TOKEN" || { echo "Set NSMP_TOKEN first — see 'make token'"; exit 1; }
	@curl -sS -X POST http://localhost:8081/api/v1/sync \
		-H "Authorization: Bearer $$NSMP_TOKEN" \
		-H 'Content-Type: application/json' -d '{"type":"all"}' | tee /dev/null

.PHONY: token
token: ## Print an admin bearer token (reads .env)
	@curl -sS -X POST http://localhost:8081/api/v1/auth/token \
		-d "username=$$(grep '^INITIAL_ADMIN_USERNAME=' .env | cut -d= -f2)" \
		--data-urlencode "password=$$(grep '^INITIAL_ADMIN_PASSWORD=' .env | cut -d= -f2)" \
		| $(PY) -c 'import json,sys; print(json.load(sys.stdin)["access_token"])'
