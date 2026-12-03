# Python runtime for scripts A (intake), C (snowflake-setup) and B (upload).
# Built from scratch by GitHub Actions on every release tag and pushed to GHCR.
FROM python:3.12-slim

# RUNTIME__*: dlt settings (no anonymous usage telemetry, quiet logs).
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src \
    REFUELS_APP_DIR=/app \
    SNOWFLAKE_TOKEN_FILE=/run/secrets/snowflake_token \
    RUNTIME__DLTHUB_TELEMETRY=false \
    RUNTIME__LOG_LEVEL=WARNING

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY alembic.ini .
COPY migrations ./migrations
COPY src ./src

# Non-root user; logs/ and reports/ are bind-mounted from the host at runtime.
RUN useradd --create-home --uid 1000 app \
    && mkdir -p /app/logs /app/reports \
    && chown app:app /app/logs /app/reports
USER app

ENTRYPOINT ["python", "-m", "refuels"]
CMD ["all"]
