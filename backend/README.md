# MarriGold API

Backend for MarriGold. Django 5.1 + Django Ninja 1.3 + PostgreSQL 16.

## Local setup

    python -m venv .venv
    source .venv/Scripts/activate      # Git Bash on Windows
    # source .venv/bin/activate        # Linux / macOS
    pip install -e ".[dev]"
    cp .env.example .env

    python manage.py migrate
    python manage.py runserver

Then:

- http://127.0.0.1:8000/api/healthz  -> {"status":"ok"}
- http://127.0.0.1:8000/api/readyz   -> {"status":"ok","db":"ok"}
- http://127.0.0.1:8000/admin/       -> empty until we add the User model

## Tests

    pytest

Defaults to SQLite locally. To run against Postgres:

    DATABASE_URL=postgres://user:pass@localhost:5432/marrigold pytest

## Lint & format

    ruff check .
    ruff format .

## Deploy

Deploy files (systemd units, Caddyfile, Postgres tuning) land in `deploy/`
in a later step. The VPS layout will be documented there when it exists.
