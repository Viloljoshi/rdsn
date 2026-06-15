# Build context must be the workspace root (context: . in docker-compose.yml)
# so that uv can resolve the full workspace during `uv sync --package gateway`.

# =============================================================================
# Stage 1: builder — install deps with uv into /app/.venv
# =============================================================================
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS builder

WORKDIR /app

# Copy workspace coordination files first (cache layer — rarely changes)
COPY pyproject.toml uv.lock .python-version ./

# Copy all workspace members (uv needs them to resolve workspace deps)
COPY packages/ packages/
COPY services/gateway/ services/gateway/

# Install only the gateway's deps into /app/.venv
# --frozen: fail if uv.lock is out of sync (CI safety)
# --no-dev: no pytest/ruff/mypy in the image
# --no-editable: install packages as wheel copies, not .pth file symlinks
#                (source dirs don't exist in the runtime image)
RUN uv sync --frozen --no-dev --no-editable --package gateway

# =============================================================================
# Stage 2: runtime — minimal image, non-root user
# =============================================================================
FROM python:3.12-slim-bookworm AS runtime

# Create non-root user (uid/gid 10001 — outside the typical 0-999 system range)
RUN groupadd --gid 10001 appgroup && \
    useradd --uid 10001 --gid 10001 --no-create-home --shell /sbin/nologin appuser

WORKDIR /app

# Copy the pre-built virtualenv from the builder stage
COPY --from=builder --chown=appuser:appgroup /app/.venv /app/.venv

# Copy application source (only the gateway app directory)
COPY --chown=appuser:appgroup services/gateway/app /app/app

# Bake prebuilt edge CLI binaries so /cli/install/{id} can serve the matching one.
# Expected names (see _binary_path in cli_package.py):
#   rshield-linux  ·  rshield-mac-arm64  ·  rshield-mac-intel  ·  rshield-windows.exe
# `make cli-dist-linux` produces rshield-linux; the CI release matrix (cli-release.yml)
# builds the mac-arm64/mac-intel/windows variants on their native runners.
# A missing binary returns 503 from /cli/install BEFORE the single-use token is
# consumed, so the operator can simply regenerate once the binary is present.
COPY --chown=appuser:appgroup services/gateway/cli-dist /app/cli-dist

# Put the venv's bin/ first on PATH
ENV PATH=/app/.venv/bin:$PATH

USER appuser

EXPOSE 8000

# Exec-form CMD (JSON array) — required for SIGTERM forwarding.
# Shell-form would spawn a /bin/sh as PID 1 that does not forward signals,
# bypassing the FastAPI lifespan cleanup (connection pool teardown, audit flush).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
