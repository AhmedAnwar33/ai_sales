.PHONY: check lint typecheck imports test test-unit test-int test-smoke-live test-cov lock migrate server seed-demo pilot-check pilot-metrics

PY := .venv/bin/python
RUFF := .venv/bin/ruff
MYPY := .venv/bin/mypy
LINT_IMPORTS := .venv/bin/lint-imports
PYTEST := .venv/bin/pytest
AIFW := .venv/bin/aifw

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

test-smoke-live:
	$(PYTEST) -o addopts="" -m smoke_live -v -s

test:
	$(PYTEST) -v

test-cov:
	$(PYTEST) --cov=framework --cov=modules --cov=cli --cov-report=term-missing -v

lock:
	.venv/bin/pip freeze --exclude-editable | LC_ALL=C sort > requirements.lock

migrate:
	$(AIFW) db-upgrade

seed-demo:
	$(AIFW) seed-demo

pilot-check:
	$(AIFW) pilot-check

pilot-metrics:
	$(PY) scripts/pilot_campaign_metrics.py

server:
	$(AIFW) server

check: lint typecheck imports test
