# Build context must be the workspace root (context: . in docker-compose.yml)

# =============================================================================
# Stage 1: builder
# =============================================================================
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder

WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./
COPY packages/ packages/
COPY services/pacs_simulator/ services/pacs_simulator/

RUN uv sync --frozen --no-dev --no-editable --package pacs_simulator

# =============================================================================
# Stage 2: runtime
# =============================================================================
FROM python:3.12-slim-bookworm AS runtime

RUN groupadd --gid 10001 appgroup && \
    useradd --uid 10001 --gid 10001 --no-create-home --shell /sbin/nologin appuser

WORKDIR /app

COPY --from=builder --chown=appuser:appgroup /app/.venv /app/.venv
COPY --chown=appuser:appgroup services/pacs_simulator/app /app/app

ENV PATH=/app/.venv/bin:$PATH
ENV HOME=/tmp

USER appuser

EXPOSE 3002

CMD ["gunicorn", "app.main:app", "--bind", "0.0.0.0:3002", "--workers", "1", "--threads", "4", "--timeout", "120", "--worker-tmp-dir", "/tmp"]
