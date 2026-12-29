.PHONY: check lint typecheck imports test test-unit test-int migrate

PY := .venv/bin/python
RUFF := .venv/bin/ruff
MYPY := .venv/bin/mypy
LINT_IMPORTS := .venv/bin/lint-imports
PYTEST := .venv/bin/pytest
ALEMBIC := .venv/bin/alembic

lint:
	$(RUFF) check framework modules tests migrations

typecheck:
	$(MYPY) framework modules

imports:
	$(LINT_IMPORTS)

test-unit:
	$(PYTEST) -m unit -v

test-int:
	$(PYTEST) -m integration -v

test:
	$(PYTEST) -v

migrate:
	$(ALEMBIC) upgrade heads

check: lint typecheck imports test
