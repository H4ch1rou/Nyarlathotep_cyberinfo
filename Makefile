PY ?= python
TAILWIND ?= ./.tools/tailwindcss

.PHONY: install css css-watch migrate run worker test lint format ingest-now check-feeds create-admin

install:
	$(PY) -m pip install -e ".[dev]"

css:
	$(TAILWIND) -i tailwind/input.css -o app/web/static/app.css --minify

css-watch:
	$(TAILWIND) -i tailwind/input.css -o app/web/static/app.css --watch

migrate:
	$(PY) -m alembic upgrade head

run: css migrate
	$(PY) -m uvicorn app.web.main:app --reload --port 9080

worker:
	$(PY) -m app.worker

test:
	$(PY) -m pytest

lint:
	$(PY) -m ruff check .
	$(PY) -m ruff format --check .

format:
	$(PY) -m ruff format .
	$(PY) -m ruff check --fix .

ingest-now:
	$(PY) -m app.cli ingest-now

check-feeds:
	$(PY) -m app.cli check-feeds

create-admin:
	$(PY) -m app.cli create-admin --email $(EMAIL)
