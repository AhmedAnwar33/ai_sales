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

RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip \
    && /opt/venv/bin/pip install ".[admin,ai]" \
    && /opt/venv/bin/pybabel compile -d framework/i18n/locales \
    && /opt/venv/bin/pybabel compile -d modules/ai_sales/locales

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
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 appuser
WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=appuser:appuser pyproject.toml alembic.ini ./
COPY --chown=appuser:appuser framework ./framework
COPY --chown=appuser:appuser modules ./modules
COPY --chown=appuser:appuser cli ./cli
COPY --chown=appuser:appuser migrations ./migrations
COPY --chown=appuser:appuser themes ./themes

USER appuser
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=3)"

CMD ["sh", "-c", "aifw db-upgrade && exec uvicorn framework.web.app:create_app --factory --host ${APP_HOST:-0.0.0.0} --port ${APP_PORT:-8080}"]
