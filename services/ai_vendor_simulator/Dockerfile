# Build context must be the workspace root (context: . in docker-compose.yml)

# =============================================================================
# Stage 1: builder
# =============================================================================
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder

WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./
COPY services/ai_vendor_simulator/ services/ai_vendor_simulator/

RUN uv sync --frozen --no-dev --no-editable --package ai_vendor_simulator

# =============================================================================
# Stage 2: runtime
# =============================================================================
FROM python:3.12-slim-bookworm AS runtime

RUN groupadd --gid 10001 appgroup && \
    useradd --uid 10001 --gid 10001 --no-create-home --shell /sbin/nologin appuser

WORKDIR /app

COPY --from=builder --chown=appuser:appgroup /app/.venv /app/.venv
COPY --chown=appuser:appgroup services/ai_vendor_simulator/ai_vendor_simulator /app/ai_vendor_simulator

ENV PATH=/app/.venv/bin:$PATH

USER appuser

EXPOSE 11115
EXPOSE 3003

CMD ["gunicorn", "ai_vendor_simulator.app:app", "--bind", "0.0.0.0:3003", "--workers", "1", "--threads", "4", "--timeout", "120"]
