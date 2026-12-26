# ArchiTinder — Local Development Makefile

DEV_SUPERUSER_EMAIL   ?= admin@local.dev
DEV_SUPERUSER_PASSWORD ?= admin1234

BACKEND_DIR  = backend
FRONTEND_DIR = frontend

SHELL := /bin/bash

# Interpreter, resolved relative to BACKEND_DIR (every call site runs after
# `cd $(BACKEND_DIR)`). Windows `python3` is a Store stub that prints "Python"
# and executes nothing, so prefer the backend venv, then a REAL python3
# (verified by executing code), then python.
PYTHON := $(shell \
	if [ -x "$(BACKEND_DIR)/.venv/Scripts/python.exe" ]; then echo .venv/Scripts/python; \
	elif [ -x "$(BACKEND_DIR)/.venv/bin/python" ]; then echo .venv/bin/python; \
	elif [ "$$(python3 -c 'print(42)' 2>/dev/null)" = "42" ]; then echo python3; \
	else echo python; fi)

.PHONY: setup dev backend frontend reset-db dashboard migrate-local test-local migrate-prod hyperparams

# ── Setup ────────────────────────────────────────────────────────────────────
setup:
	@echo "==> Installing backend dependencies..."
	cd $(BACKEND_DIR) && $(PYTHON) -m pip install -r requirements.txt
	@echo "==> Running migrations..."
	cd $(BACKEND_DIR) && $(PYTHON) manage.py migrate
	@echo "==> Creating superuser (if not exists)..."
	cd $(BACKEND_DIR) && $(PYTHON) manage.py shell -c \
		"from django.contrib.auth import get_user_model; U = get_user_model(); U.objects.filter(email='$(DEV_SUPERUSER_EMAIL)').exists() or U.objects.create_superuser('admin', '$(DEV_SUPERUSER_EMAIL)', '$(DEV_SUPERUSER_PASSWORD)')"
	@echo "==> Installing frontend dependencies..."
	cd $(FRONTEND_DIR) && npm install
	@echo "==> Setup complete."

# ── Dev (both servers) ───────────────────────────────────────────────────────
# Port guard: if 8001/5174 are already bound, a stale server keeps serving OLD
# code while `make dev` half-fails silently (runserver dies on "port in use",
# vite drifts to 5175 which bucket CORS rejects) — fail loudly instead.
dev:
	@for p in 8001 5174; do \
		if lsof -ti tcp:$$p >/dev/null 2>&1; then \
			echo "ERROR: port $$p already in use — a stale dev server would serve OLD code."; \
			echo "  free it:  lsof -ti tcp:$$p | xargs kill"; \
			exit 1; \
		fi; \
	done
	@trap 'kill 0' INT TERM; \
	(cd $(BACKEND_DIR) && $(PYTHON) manage.py runserver 8001) & \
	(cd $(FRONTEND_DIR) && npm run dev) & \
	wait

# ── Backend only ─────────────────────────────────────────────────────────────
backend:
	cd $(BACKEND_DIR) && $(PYTHON) manage.py runserver 8001

# ── Frontend only ────────────────────────────────────────────────────────────
frontend:
	cd $(FRONTEND_DIR) && npm run dev

# ── Reset DB (migrations only, no wipe) ─────────────────────────────────────
reset-db:
	cd $(BACKEND_DIR) && $(PYTHON) manage.py migrate

# ── Hyperparameter table (generated from settings.py RECOMMENDATION) ───────
# docs/algorithm-hyperparameters.md is generated; CI fails when it is stale.
hyperparams:
	$(PYTHON) tools/gen-hyperparams.py

# ── Dashboard (open committed project state view) ──────────────────────────
dashboard:
	@command -v open >/dev/null 2>&1 && open project/dashboard.html || echo "Open project/dashboard.html in a browser."

# -- Local DB migrate (DDL via neondb_owner; prompts for pw, nothing persisted) --
# Local runtime user make_web_app has no DDL (INFRA-DB-1). Applies pending migrations
# to your LOCAL dev branch as neondb_owner, keeping DB_HOST/NAME from backend/.env so
# DDL hits LOCAL, never prod. Password is prompted (read -s), never written to disk.
# Runtime .env untouched. Procedure: docs/runbooks/local-setup.md §4 (INFRA-DB-1/ENV-1).
migrate-local:
	@cd $(BACKEND_DIR); \
	HOST=$$(grep -E '^DB_HOST=' .env | cut -d= -f2-); \
	NAME=$$(grep -E '^DB_NAME=' .env | cut -d= -f2-); \
	echo; echo "Pending migrations (as current runtime user):"; \
	$(PYTHON) manage.py showmigrations 2>/dev/null | grep '\[ \]' || echo "  (none -- DB already current)"; \
	echo; echo "LOCAL migrate target  ->  HOST=$$HOST  NAME=$$NAME  USER=neondb_owner"; \
	echo "WARNING: runs DDL as neondb_owner. Confirm HOST above is your LOCAL dev branch, NOT production."; \
	read -p "Proceed? type 'yes': " ANS; \
	if [ "$$ANS" != "yes" ]; then echo "aborted."; exit 1; fi; \
	read -s -p "neondb_owner password: " PW; echo; \
	DB_USER=neondb_owner DB_PASSWORD="$$PW" $(PYTHON) manage.py migrate && { echo; echo "Done. Runtime .env unchanged (still make_web_app)."; }

# -- Prod DB migrate ------------------------------------------------------------
migrate-prod:
	@echo "Production is on AWS: infra/aws/archi.sh server migrate, see docs/runbooks/deploy.md"; exit 1

# -- Local pytest (CI-shape Postgres run; test DB via neondb_owner CREATEDB) ----
# Local runtime user make_web_app has no CREATEDB (INFRA-DB-1), so pytest-django
# cannot create its test database -> "permission denied to create database". This
# runs pytest as neondb_owner (which HAS CREATEDB), keeping DB_HOST/NAME from
# backend/.env so the throwaway test_<DB_NAME> lands on your LOCAL dev branch,
# NEVER prod. Password is prompted (read -s), never written to disk. Runtime .env
# is untouched. This is a CI-shape run against real Postgres+pgvector -- the
# conftest SQLite override is NOT load-bearing (see backend/conftest.py docstring).
# Pass pytest args via ARGS, e.g.  make test-local ARGS="-x -k liked_buildings"
# Procedure: docs/runbooks/local-setup.md §5 (INFRA-DB-1/DB-2).
test-local:
	@cd $(BACKEND_DIR); \
	HOST=$$(grep -E '^DB_HOST=' .env | cut -d= -f2-); \
	NAME=$$(grep -E '^DB_NAME=' .env | cut -d= -f2-); \
	PORT=$$(grep -E '^DB_PORT=' .env | cut -d= -f2-); \
	echo "LOCAL test DB target  ->  HOST=$$HOST  DB=test_$$NAME (created + dropped)  USER=neondb_owner"; \
	echo "WARNING: creates a throwaway test DB as neondb_owner. Confirm HOST above is your LOCAL dev branch, NOT production."; \
	read -p "Proceed? type 'yes': " ANS; \
	if [ "$$ANS" != "yes" ]; then echo "aborted."; exit 1; fi; \
	read -s -p "neondb_owner password: " PW; echo; \
	DB_HOST="$$HOST" DB_NAME="$$NAME" DB_PORT="$$PORT" DB_USER=neondb_owner DB_PASSWORD="$$PW" $(PYTHON) -m pytest $(ARGS)
