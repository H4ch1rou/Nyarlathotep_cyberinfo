# syntax=docker/dockerfile:1

# --- Etapa 1: compila el CSS con el CLI standalone de Tailwind (sin Node) ---
FROM debian:bookworm-slim AS css
ARG TAILWIND_VERSION=v4.3.3
ARG TARGETARCH
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN case "${TARGETARCH:-amd64}" in \
      arm64) TW_ARCH=linux-arm64 ;; \
      *)     TW_ARCH=linux-x64 ;; \
    esac \
    && curl -fsSL -o /usr/local/bin/tailwindcss \
       "https://github.com/tailwindlabs/tailwindcss/releases/download/${TAILWIND_VERSION}/tailwindcss-${TW_ARCH}" \
    && chmod +x /usr/local/bin/tailwindcss
WORKDIR /build
COPY tailwind ./tailwind
COPY app/web/templates ./app/web/templates
COPY app/web/static ./app/web/static
RUN tailwindcss -i tailwind/input.css -o /build/app.css --minify

# --- Etapa 2: runtime ---
FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /srv --shell /usr/sbin/nologin app

WORKDIR /srv
COPY pyproject.toml README.md ./
COPY app ./app
RUN pip install .
COPY alembic.ini ./
COPY alembic ./alembic
COPY config ./config
COPY --from=css /build/app.css ./app/web/static/app.css

RUN mkdir -p /srv/data && chown -R app:app /srv/data
USER app

EXPOSE 9080
CMD ["uvicorn", "app.web.main:app", "--host", "0.0.0.0", "--port", "9080", "--proxy-headers", "--forwarded-allow-ips", "127.0.0.1", "--timeout-graceful-shutdown", "5"]
