.PHONY: install run test lint typecheck check

install:
	python3.12 -m venv .venv
	. .venv/bin/activate && pip install -r requirements-dev.txt

run:
	. .venv/bin/activate && uvicorn app.main:app --reload

test:
	. .venv/bin/activate && pytest

lint:
	. .venv/bin/activate && ruff check . && ruff format --check .

typecheck:
	. .venv/bin/activate && mypy app

check: lint typecheck test
