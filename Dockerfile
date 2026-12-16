FROM python:3.14-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /srv/service

RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --frozen --no-install-project

COPY . .

RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen


FROM python:3.14-slim AS runtime

# Set environment variables
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PROMETHEUS_MULTIPROC_DIR=/var/tmp/prometheus_multiproc_dir

# Setup prometheus directory
RUN mkdir -p $PROMETHEUS_MULTIPROC_DIR \
    && chown www-data $PROMETHEUS_MULTIPROC_DIR \
    && chmod g+w $PROMETHEUS_MULTIPROC_DIR \
    && apt-get update \
    && apt-get upgrade -y \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv/service

COPY --from=builder /srv/service/.venv /srv/service/.venv

RUN pip uninstall -y setuptools wheel pip

# Copy application code
COPY src/eoxhub_credentials_manager ./src/eoxhub_credentials_manager
COPY templates ./templates
COPY gunicorn.conf.py .

USER www-data

ENV PATH="/srv/service/.venv/bin:$PATH"
ENV UV_CACHE_DIR="/tmp/.uv-cache"

CMD ["/srv/service/.venv/bin/gunicorn", "--bind=[::]:8080", "--config", "gunicorn.conf.py", "--workers=1", "-k", "uvicorn.workers.UvicornWorker", "--log-level=INFO", "eoxhub_credentials_manager.app:app"]