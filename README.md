# Nyarlathotep_cyberinfo

Agregador multiusuario de noticias de ciberseguridad (FastAPI + SQLAlchemy + HTMX + Tailwind).

> README en construcción: la versión completa llega en la fase 6.

## Arranque rápido (local)

```bash
python -m venv .venv && .venv/Scripts/pip install -e ".[dev]"   # Linux/macOS: .venv/bin/pip
cp .env.example .env            # en local por http: COOKIE_SECURE=false
make css migrate                 # o .\scripts\tasks.ps1 css / migrate
python -m app.cli create-admin --email admin@example.com
make run                         # web en http://localhost:8000
make worker                      # scheduler + ingesta (otra terminal)
```

## Docker

```bash
cp .env.example .env
docker compose up --build -d
docker compose exec web python -m app.cli create-admin --email admin@example.com
```
