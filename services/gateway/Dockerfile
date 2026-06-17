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
# Stage 1b: cli-builder — build the self-contained Linux `rshield` edge binary
# with the full burnt-in pixel-redaction stack (RapidOCR + Presidio + OpenCV +
# spaCy model) baked in, so the gateway can always serve a fresh, in-sync Linux
# binary from /cli/install — no separate `make cli-dist-linux` + commit step.
# Mirrors the `cli-dist-linux` Makefile target. mac/Windows binaries can't be
# cross-compiled here; CI builds those and start.sh syncs them into cli-dist/.
#
# This runs on every gateway image build (~3–5 min). Docker layer caching keeps
# it from re-running unless the CLI/anonymiser/lock inputs below actually change.
# =============================================================================
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS cli-builder

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends binutils && \
    rm -rf /var/lib/apt/lists/*

# Only the inputs the binary actually needs — keeps this layer cached across
# gateway-only changes (dashboard, other services, app code don't bust it).
COPY pyproject.toml uv.lock .python-version ./
COPY packages/ packages/

RUN uv sync --package radiantshield_cli

# Same flags as `make cli-dist-linux`: bundle OCR + Presidio + spaCy model offline.
RUN uv run --package radiantshield_cli --with pyinstaller \
        --with rapidocr-onnxruntime --with presidio-analyzer --with opencv-python-headless \
        --with https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl \
        pyinstaller --onefile --clean --name rshield-linux \
        --collect-all pydicom --collect-all pynetdicom --collect-all keyring --collect-all textual --collect-all shellingham \
        --collect-all rapidocr_onnxruntime --collect-all onnxruntime --collect-all presidio_analyzer --collect-all en_core_web_sm --collect-all cv2 \
        --distpath /out --workpath /tmp/b --specpath /tmp/b \
        packages/cli/packaging/rshield_launcher.py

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
#
# Two sources, layered:
#   1. services/gateway/cli-dist/ from the build context — carries the mac/Windows
#      binaries that CI built on native runners and start.sh synced from S3 (the
#      committed .gitignore keeps rshield-* out of git; only real artifacts land here).
#   2. rshield-linux freshly built in the cli-builder stage above — always present
#      and in-sync with the deployed source, overlaid on top.
# A missing binary returns 503 from /cli/install BEFORE the single-use token is
# consumed, so the operator can simply regenerate once the binary is present.
COPY --chown=appuser:appgroup services/gateway/cli-dist /app/cli-dist
COPY --from=cli-builder --chown=appuser:appgroup /out/rshield-linux /app/cli-dist/rshield-linux

# Put the venv's bin/ first on PATH
ENV PATH=/app/.venv/bin:$PATH

USER appuser

EXPOSE 8000

# Exec-form CMD (JSON array) — required for SIGTERM forwarding.
# Shell-form would spawn a /bin/sh as PID 1 that does not forward signals,
# bypassing the FastAPI lifespan cleanup (connection pool teardown, audit flush).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
