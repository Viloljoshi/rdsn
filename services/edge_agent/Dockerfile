# Build context must be the workspace root (context: . when used in compose).
# Glibc base only — Alpine/musl breaks pynetdicom & cryptography wheels (CLAUDE.md).

# =============================================================================
# Stage 1: builder
# =============================================================================
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder

WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./
COPY packages/ packages/
COPY services/edge_agent/ services/edge_agent/

RUN uv sync --frozen --no-dev --no-editable --package edge_agent

# =============================================================================
# Stage 2: runtime
# =============================================================================
FROM python:3.12-slim-bookworm AS runtime

RUN groupadd --gid 10001 appgroup && \
    useradd --uid 10001 --gid 10001 --no-create-home --shell /sbin/nologin appuser

WORKDIR /app

COPY --from=builder --chown=appuser:appgroup /app/.venv /app/.venv
COPY --chown=appuser:appgroup services/edge_agent/edge_agent /app/edge_agent

ENV PATH=/app/.venv/bin:$PATH

# Default storage locations inside the container (bind-mount a volume here so the
# vault + master key + state survive restarts). Bind-mount the ingest folder read-only.
ENV VAULT_DB_PATH=/data/edge_vault.db \
    STATE_DB_PATH=/data/edge_state.db \
    STAGING_DIR=/data/staging \
    EDGE_KEY_PATH=/data/edge_master.key \
    CONTROL_SOCKET_PATH=/data/edge_agent.sock

USER appuser

# The daemon makes only OUTBOUND connections; no port is exposed.
CMD ["radiantshield-agent"]
