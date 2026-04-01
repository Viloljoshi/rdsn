# Build context must be the workspace root (context: . in docker-compose.yml)

# =============================================================================
# Stage 1: builder
# =============================================================================
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder

WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./
COPY packages/ packages/
COPY services/audit_log/ services/audit_log/

RUN uv sync --frozen --no-dev --no-editable --package audit_log

# =============================================================================
# Stage 2: runtime
# =============================================================================
FROM python:3.12-slim-bookworm AS runtime

RUN groupadd --gid 10001 appgroup && \
    useradd --uid 10001 --gid 10001 --no-create-home --shell /sbin/nologin appuser

WORKDIR /app

COPY --from=builder --chown=appuser:appgroup /app/.venv /app/.venv
COPY --chown=appuser:appgroup services/audit_log/app /app/app

ENV PATH=/app/.venv/bin:$PATH

USER appuser

EXPOSE 8005

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8005", "--no-access-log"]
