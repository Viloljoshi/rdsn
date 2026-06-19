SHELL := /bin/bash
COMPOSE_PROJECT_NAME ?= dicom-platform
export COMPOSE_PROJECT_NAME

.PHONY: help up down destroy demo-reset logs test migrate lint \
        cli-install cli-wheel cli-image cli-binary cli-test cli-dist-linux cli-dist-mac

# Default target
.DEFAULT_GOAL := help

## help: Print this help message
help:
	@echo "RadiantShield — Developer Makefile"
	@echo ""
	@echo "Usage: make <target> [option=value]"
	@echo ""
	@grep -E '^## ' $(MAKEFILE_LIST) | sed 's/## /  /' | column -t -s ':'

## up: Start all services in detached mode (builds gateway image if needed)
up:
	DOCKER_BUILDKIT=1 docker compose up -d --build

## down: Stop and remove containers (volumes are preserved)
down:
	docker compose down

## destroy: Stop containers AND delete all volumes (DATA LOSS — use with care)
destroy:
	@[ "$${FORCE}" = "1" ] || \
		(read -p "This destroys ALL data volumes. Continue? [y/N] " ans && [ "$$ans" = "y" ]) || \
		(echo "Aborted." && exit 1)
	docker compose down -v

## demo-reset: Destroy all volumes and bring the full stack up clean (pre-demo prep)
demo-reset:
	FORCE=1 $(MAKE) destroy
	$(MAKE) up

## logs: Tail logs for all services (use `make logs service=gateway` for one)
logs:
	docker compose logs -f $(service)

## test: Run the full test suite (each service in its own pytest session to avoid app-package namespace collisions)
test:
	uv run pytest packages/ -v
	uv run pytest services/auth -v
	uv run pytest services/gateway -v
	uv run pytest services/dicom_scp -v
	uv run pytest services/anon_engine -v
	uv run pytest services/secure_ledger -v
	uv run pytest services/restore_engine -v
	uv run pytest services/audit_log -v
	uv run pytest services/pacs_simulator -v

## migrate: Placeholder — Alembic migrations are Phase 2 scope
migrate:
	@echo "No migrations yet — run Alembic from each service directory."
	@echo "This target will be populated in Phase 2 (Auth & Gateway Core)."

## lint: Run ruff + mypy across the workspace
lint:
	uv run ruff check .
	uv run mypy packages/ services/

# ── Edge CLI distribution artifacts ──────────────────────────────────────────
# The CLI ships to hospital edge boxes. Each target produces one distribution
# form; pick the one that matches the deployment environment (see
# docs/edge-cli-guide.md → "Distribution & deployment"). Self-contained forms
# (image, binary) work air-gapped; the wheel fetches deps at install time.

## cli-test: Run the edge CLI test suite
cli-test:
	uv run --package radiantshield_cli pytest packages/cli -v

## cli-install: Install the CLI locally with pipx (dev/test convenience)
cli-install:
	pipx install --force ./packages/cli

## cli-wheel: Build the wheel + sdist into packages/cli/dist/ (deps fetched at install)
cli-wheel:
	uv build packages/cli --out-dir packages/cli/dist
	@echo "Built → packages/cli/dist/  (install: pipx install <the>.whl)"

## cli-image: Build the self-contained Docker image (all deps baked in)
cli-image:
	docker build -f packages/cli/Dockerfile -t radiantshield-cli:latest .
	@echo "Built image radiantshield-cli:latest  (run: docker run --rm radiantshield-cli doctor)"

## cli-dist-linux: Build the Linux x86_64 edge binary into services/gateway/cli-dist/ (baked into the gateway image)
# --platform=linux/amd64 pins x86_64 so the binary runs on typical cloud servers
# even when this build host is Apple Silicon (qemu-emulated; slower but portable).
cli-dist-linux:
	docker run --rm --platform=linux/amd64 -v "$$PWD":/app -w /app ghcr.io/astral-sh/uv:python3.12-bookworm-slim bash -lc '\
		apt-get update >/dev/null && apt-get install -y binutils >/dev/null && \
		uv sync --package radiantshield_cli >/dev/null 2>&1 && \
		uv run --package radiantshield_cli --with pyinstaller $(OCR_WITH) pyinstaller --onefile --clean \
			--name rshield-linux --collect-all pydicom --collect-all pynetdicom --collect-all keyring --collect-all textual --collect-all shellingham \
			$(OCR_COLLECT) \
			--distpath services/gateway/cli-dist --workpath /tmp/b --specpath /tmp/b \
			packages/cli/packaging/rshield_launcher.py'
	@echo "Built services/gateway/cli-dist/rshield-linux — rebuild the gateway image to bake it in."

# spaCy English model wheel — required by Presidio for PII NER, bundled into the
# binary so it loads offline (no `spacy download` at runtime).
SPACY_MODEL_WHEEL = https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl

# Burnt-in pixel redaction (RapidOCR + Presidio + OpenCV + spaCy model) is bundled
# INTO the edge binary so it works offline with no pip install. RapidOCR is ONNX
# (models ship in the wheel); --collect-all pulls each package's data files. The
# pixel deps are listed explicitly (the workspace [pixel] extra isn't resolvable
# by name in `uv run --with`).
# `click` is REQUIRED in the build env: spaCy's __init__ imports its CLI which
# imports click; without it `import spacy` fails during PyInstaller analysis, so
# collect_submodules('spacy') returns 0 and NONE of spaCy's compiled submodules
# (parts_of_speech, …) get bundled → presidio fails to import at runtime →
# pixel redaction silently no-ops. With click present, collect picks up all ~916.
OCR_WITH   = --with rapidocr-onnxruntime --with presidio-analyzer \
	--with opencv-python-headless --with click --with $(SPACY_MODEL_WHEEL)
# NOTE: --collect-all alone is NOT enough for Presidio's spaCy backend. spaCy
# discovers its language/factory plugins via importlib.metadata ENTRY POINTS
# (the `catalogue` registry); PyInstaller drops those unless we --copy-metadata
# and collect the whole spaCy ecosystem. Without this, presidio_analyzer imports
# but spacy.load() fails at runtime → is_available()/the pass silently no-ops and
# burnt-in PHI ships labelled "anonymised". The startup self-test guards against a
# regression here, but these flags are what make the stack actually work.
OCR_COLLECT = --collect-all rapidocr_onnxruntime --collect-all onnxruntime \
	--collect-all presidio_analyzer --collect-all en_core_web_sm --collect-all cv2 \
	--collect-all spacy --collect-all thinc --collect-all srsly --collect-all catalogue \
	--collect-all cymem --collect-all preshed --collect-all murmurhash --collect-all wasabi \
	--collect-all blis --collect-all spacy_legacy --collect-all spacy_loggers \
	--collect-all weasel --collect-all langcodes --collect-all confection --collect-all click \
	--collect-submodules spacy \
	--copy-metadata presidio_analyzer --copy-metadata spacy --copy-metadata en_core_web_sm \
	--copy-metadata catalogue --copy-metadata thinc --copy-metadata srsly --copy-metadata numpy

## cli-dist-mac: Build the macOS edge binary NATIVELY (run on a Mac) into services/gateway/cli-dist/
cli-dist-mac:
	uv run --package radiantshield_cli --with pyinstaller $(OCR_WITH) pyinstaller --onefile --clean \
		--name rshield-mac --collect-all pydicom --collect-all pynetdicom --collect-all keyring --collect-all textual --collect-all shellingham \
		$(OCR_COLLECT) \
		--distpath services/gateway/cli-dist --workpath /tmp/rs-build --specpath /tmp/rs-build \
		packages/cli/packaging/rshield_launcher.py
	@echo "Built services/gateway/cli-dist/rshield-mac — rebuild the gateway image to bake it in."

## cli-binary: Build a self-contained single-file 'rshield' binary for THIS OS via PyInstaller
cli-binary:
	uv run --package radiantshield_cli --with pyinstaller $(OCR_WITH) pyinstaller \
		--onefile --clean --name rshield \
		--collect-all pydicom --collect-all pynetdicom \
		$(OCR_COLLECT) \
		--distpath packages/cli/dist --workpath packages/cli/build \
		--specpath packages/cli/build \
		packages/cli/packaging/rshield_launcher.py
	@echo "Built → packages/cli/dist/rshield  (a single-file binary; no Python needed on the target)"
	@echo "NOTE: PyInstaller does not cross-compile — build on the same OS/arch as the target box."
