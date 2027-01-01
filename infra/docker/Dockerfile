FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY pyproject.toml README.md alembic.ini ./
COPY framework ./framework
COPY modules ./modules
COPY cli ./cli
COPY migrations ./migrations
COPY themes ./themes
COPY scripts ./scripts

RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip \
    && /opt/venv/bin/pip install -e ".[admin,ai]" \
    && /opt/venv/bin/pybabel compile -d framework/i18n/locales \
    && /opt/venv/bin/pybabel compile -d modules/ai_sales/locales \
    && /opt/venv/bin/pybabel compile -d modules/contacts_demo/locales \
    && /opt/venv/bin/pybabel compile -d modules/odoo_connector/locales

FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    APP_ENV="production" \
    APP_HOST="0.0.0.0" \
    APP_PORT="8080"

RUN apt-get update -qq \
    && apt-get install -y -qq --no-install-recommends \
        libpango-1.0-0 \
        libpangocairo-1.0-0 \
        libgdk-pixbuf-2.0-0 \
        libcairo2 \
        libharfbuzz-subset0 \
        shared-mime-info \
        fonts-dejavu-core \
        postgresql-client \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 appuser
WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --from=builder --chown=appuser:appuser /app/pyproject.toml /app/alembic.ini ./
COPY --from=builder --chown=appuser:appuser /app/framework ./framework
COPY --from=builder --chown=appuser:appuser /app/modules ./modules
COPY --from=builder --chown=appuser:appuser /app/cli ./cli
COPY --from=builder --chown=appuser:appuser /app/migrations ./migrations
COPY --from=builder --chown=appuser:appuser /app/themes ./themes
COPY --from=builder --chown=appuser:appuser /app/scripts ./scripts

USER appuser
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import os, urllib.request; port = os.environ.get('APP_PORT', '8080'); urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3)"

CMD ["sh", "-c", "aifw db-upgrade && exec uvicorn framework.web.app:create_app --factory --host ${APP_HOST:-0.0.0.0} --port ${APP_PORT:-8080}"]
