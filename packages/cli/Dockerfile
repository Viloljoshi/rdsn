# RadiantShield edge CLI / relay agent.
# Build context must be the workspace root (context: . in docker-compose.yml).
#
#   docker build -f packages/cli/Dockerfile -t radiantshield-cli .
#   docker run --rm -it radiantshield-cli doctor
# The image ENTRYPOINT is `rshield`, so `... radiantshield-cli <subcommand>` works.
#
# slim-bookworm (NOT alpine): musl libc breaks pynetdicom/pydicom wheels.

# =============================================================================
# Stage 1: builder
# =============================================================================
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder

WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./
COPY packages/ packages/

RUN uv sync --frozen --no-dev --no-editable --package radiantshield_cli

# =============================================================================
# Stage 2: runtime
# =============================================================================
FROM python:3.12-slim-bookworm AS runtime

RUN groupadd --gid 10001 appgroup && \
    useradd --uid 10001 --gid 10001 --create-home --shell /sbin/nologin appuser

WORKDIR /app

COPY --from=builder --chown=appuser:appgroup /app/.venv /app/.venv

ENV PATH=/app/.venv/bin:$PATH
ENV HOME=/home/appuser

USER appuser

# Agent's default C-STORE SCP + STOW-RS ports (only used in `rs agent`).
EXPOSE 11119 8089

ENTRYPOINT ["rshield"]
CMD ["--help"]
