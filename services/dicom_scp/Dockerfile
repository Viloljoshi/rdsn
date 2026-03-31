# Build context must be the workspace root (context: . in docker-compose.yml)

# =============================================================================
# Stage 1: builder
# =============================================================================
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder

WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./
COPY packages/ packages/
COPY services/dicom_scp/ services/dicom_scp/

RUN uv sync --frozen --no-dev --no-editable --package dicom_scp

# =============================================================================
# Stage 2: runtime
# =============================================================================
FROM python:3.12-slim-bookworm AS runtime

RUN groupadd --gid 10001 appgroup && \
    useradd --uid 10001 --gid 10001 --no-create-home --shell /sbin/nologin appuser

WORKDIR /app

COPY --from=builder --chown=appuser:appgroup /app/.venv /app/.venv
COPY --chown=appuser:appgroup services/dicom_scp/dicom_scp /app/dicom_scp

ENV PATH=/app/.venv/bin:$PATH

USER appuser

# DICOM C-STORE port — must match DICOM_PORT env var (default 11112)
EXPOSE 11112

CMD ["python", "-m", "dicom_scp.main"]
