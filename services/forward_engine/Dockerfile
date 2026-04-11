# =============================================================================
# Stage 1: builder
# =============================================================================
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder

WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./
COPY packages/ packages/
COPY services/forward_engine/ services/forward_engine/

RUN uv sync --frozen --no-dev --no-editable --package forward_engine

# =============================================================================
# Stage 2: runtime
# =============================================================================
FROM python:3.12-slim-bookworm AS runtime

RUN groupadd --gid 10001 appgroup && \
    useradd --uid 10001 --gid 10001 --no-create-home --shell /sbin/nologin appuser

WORKDIR /app

COPY --from=builder --chown=appuser:appgroup /app/.venv /app/.venv
COPY --chown=appuser:appgroup services/forward_engine/forward_engine /app/forward_engine

ENV PATH=/app/.venv/bin:$PATH

USER appuser

# Prometheus metrics port
EXPOSE 8006

CMD ["python", "-m", "forward_engine.main"]
