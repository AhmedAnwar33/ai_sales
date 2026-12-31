.PHONY: check lint typecheck imports test test-unit test-int test-cov lock migrate

PY := .venv/bin/python
RUFF := .venv/bin/ruff
MYPY := .venv/bin/mypy
LINT_IMPORTS := .venv/bin/lint-imports
PYTEST := .venv/bin/pytest
ALEMBIC := .venv/bin/alembic

lint:
	$(RUFF) check framework modules cli tests migrations

typecheck:
	$(MYPY) framework modules cli

imports:
	$(LINT_IMPORTS)

test-unit:
	$(PYTEST) -m unit -v

test-int:
	$(PYTEST) -m integration -v

test:
	$(PYTEST) -v

test-cov:
	$(PYTEST) --cov=framework --cov=modules --cov=cli --cov-report=term-missing -v

lock:
	.venv/bin/pip freeze --exclude-editable | LC_ALL=C sort > requirements.lock

migrate:
	.venv/bin/aifw db-upgrade

check: lint typecheck imports test
