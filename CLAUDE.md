# CLAUDE.md

## Project Overview

DICOM anonymisation platform — receives medical imaging studies via DICOM C-STORE, anonymises PHI, stores files in object storage, and supports restore/re-identification. Built as a Docker Compose microservices stack for clinical demos and production use.

## Repository Layout

```
dicom-platform/
├── pyproject.toml          # uv workspace root (not itself a package)
├── uv.lock                 # single lockfile for all workspace members
├── .python-version         # 3.12
├── Makefile                # primary entry point for dev commands
├── docker-compose.yml      # full stack definition
├── .env.example            # all env vars with placeholder values
├── packages/
│   └── shared/             # internal library used by all Python services
├── services/
│   ├── auth/               # FastAPI, JWT issuance, port 8001 (internal)
│   ├── gateway/            # FastAPI, only external HTTP service, port 8000
│   ├── dicom_scp/          # pynetdicom SCP, port 11112 + deliver worker thread
│   ├── anon_engine/        # blocking worker, no HTTP (metrics on 8002)
│   ├── restore_engine/     # blocking worker, no HTTP (metrics on 8003)
│   ├── secure_ledger/      # FastAPI, encrypted PHI store, port 8004 (internal)
│   ├── audit_log/          # FastAPI, append-only events, port 8005 (internal)
│   ├── pacs_simulator/     # Flask/Gunicorn, opt-in demo client, port 3002
│   └── dashboard/          # Next.js 15 SPA, port 3001
├── infra/
│   ├── postgres/           # init schemas + manual migration scripts
│   ├── prometheus/
│   └── grafana/
└── docs/
    ├── brainstorms/        # pre-plan requirements exploration
    ├── plans/              # implementation plans (YYYY-MM-DD-NNN-<type>-<slug>-plan.md)
    └── solutions/          # post-mortem learnings by category
```

## Tech Stack

- **Python 3.12**, uv workspace monorepo
- **FastAPI 0.115+** / uvicorn for HTTP services; **pynetdicom** for DICOM SCP
- **Flask 3.0** / Gunicorn for PACS Simulator only
- **Next.js 15** (App Router), React 19, TypeScript 5, Tailwind CSS 4, SWR
- **asyncpg** (FastAPI services) / **psycopg2-binary** (worker processes)
- **Valkey 8** (Redis-compatible) for job queues and pub/sub
- **MinIO** (S3-compatible) — 3 buckets: `originals/`, `anonymised/`, `processed/`
- **PostgreSQL 17 × 2**: `alias_ledger` (studies + PHI mappings) and `audit_log` (events)
- **Prometheus + Grafana** on a dedicated monitoring network
- **pytest 8** + pytest-asyncio; **jest** + React Testing Library for dashboard

## Common Commands

```bash
make up              # build images and start full stack
make down            # stop containers (preserve volumes)
make destroy         # stop + delete all volumes (DATA LOSS; prompts unless FORCE=1)
make demo-reset      # FORCE=1 destroy + up (pre-demo clean slate)
make logs            # tail all logs
make logs service=gateway   # tail one service
make test            # run all pytest sessions
make lint            # ruff check + mypy
```

**Run a specific service's tests:**
```bash
uv run pytest packages/ -v
uv run pytest services/auth -v
uv run pytest services/gateway -v
uv run pytest services/dicom_scp -v
uv run pytest services/anon_engine -v
uv run pytest services/secure_ledger -v
uv run pytest services/restore_engine -v
uv run pytest services/audit_log -v
uv run pytest services/pacs_simulator -v
```

**Dashboard tests:**
```bash
cd services/dashboard && npm test
```

**Linting / type-checking:**
```bash
uv run ruff check .          # line-length: 100, target-version: py312
uv run mypy packages/ services/
```

**Start PACS Simulator (opt-in profile):**
```bash
docker compose --profile pacs_simulator up pacs-simulator
```

**Run a service locally without Docker:**
```bash
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload   # FastAPI services
uv run python -m dicom_scp.main                                     # DICOM SCP
uv run python -m anon_engine.main                                   # worker processes
```

## Architecture

### Network Topology (4 Docker networks)

- `frontend` (bridge): gateway, dicom-scp, dashboard, pacs-simulator — internet-accessible
- `backend` (bridge, `internal: true`): gateway, auth, anon-engine, restore-engine, secure-ledger, audit-log, db-ledger, db-audit, valkey — no outbound internet
- `storage` (bridge): gateway, dicom-scp, anon-engine, restore-engine, minio
- `monitoring` (bridge): all services — Prometheus scrapes `/metrics`

### Study Pipeline

```
PACS / storescu → [DICOM SCP :11112]
                     writes originals/{org}/{study_uid}/{sop_uid}.dcm to MinIO
                     upserts studies row (status: receiving)
                     on EVT_RELEASED → status: received, enqueues anon_jobs
                          ↓ Valkey: anon_jobs
                  [Anon Engine]
                     BLMOVE anon_jobs → anon_jobs_processing (atomic, crash-safe)
                     writes anonymised/{org}/{alias_id}/{anon_sop_uid}.dcm
                     stores encrypted PHI in Secure Ledger
                     status: anonymised, emits webhook
                     optionally enqueues deliver_jobs (auto-send)
                          ↓ Valkey: deliver_jobs
                  [DICOM SCP deliver worker]
                     C-STORE push to destination PACS
                     status: delivered
                  — or —
                  [Gateway POST /studies/{alias_id}/restore]
                     accepts ZIP → enqueues restore_jobs
                          ↓ Valkey: restore_jobs
                  [Restore Engine]
                     re-injects PHI, writes processed/{org}/{alias_id}/restore.zip
                     status: restored
```

### Study Status State Machine

```
receiving → received → anonymising → anonymised → delivered → restoring → restored
```

Defined in `packages/shared/shared/study_status.py`.

## Code Patterns

### FastAPI App Factory

Every FastAPI service follows the same structure:

1. Module-level: `settings = ServiceSettings()`, `configure_logging(...)`, `instrumentator = make_instrumentator(...)`
2. `@asynccontextmanager async def lifespan(app)` — opens/closes asyncpg pool, Redis, MinIO client
3. `def create_app() -> FastAPI` — assembles the app: `lifespan=`, `instrumentator.instrument(app)`, `instrumentator.expose(app)`, middleware, routers
4. Module-level `app = create_app()` for uvicorn CMD

### Worker Pattern (Anon Engine, Restore Engine)

- Plain Python `__main__` scripts (`python -m service.main`), not FastAPI
- `BLMOVE` with a short timeout for atomic job pickup (crash-safe)
- Startup orphan recovery: re-queue jobs stuck in `*_processing` from a prior crash
- Periodic stale scan every 300 seconds for jobs stuck in in-progress DB states
- `db_factory()` callable returns a new psycopg2 connection per call (psycopg2 connections are not thread-safe)

### Settings Pattern

All services subclass `shared.settings.BaseAppSettings` (pydantic-settings). Fields with no default require env vars to be set at startup.

### Error Response Convention

All errors use: `{"error": {"code": "snake_case_code", "message": "Human message"}}`

### Test Pattern

- `conftest.py` in each service inserts the service root into `sys.path` (required — services are not editable installs)
- Use `httpx.AsyncClient(transport=ASGITransport(app=app))` for async route tests (not `TestClient`) — required for lifespan execution
- Inject test config via `monkeypatch.setenv()` before calling `create_app()`
- Override DB/Redis/MinIO deps via `app.dependency_overrides` in fixtures

## PHI Safety Rules — Must Not Break

- `study_instance_uid` is **never returned** in any client-facing API response — only `alias_id` (UUID) is exposed
- Do **not** log query strings (may contain PHI) — `RequestContextMiddleware` binds `path` only, not `request.url`
- The audit log `POST /internal/events` accepts `study_instance_uid` for routing but **never persists** it
- In pydicom anonymisation: `ds.remove_private_tags()` **must come before** embedding the alias in the private block — reversing the order silently erases the alias

## Key Gotchas

1. **PACS Simulator is not started by `make up`** — requires `--profile pacs_simulator`
2. **Valkey password must be alphanumeric only** — `--requirepass` in shell; special chars break quoting
3. **Database URL is `postgresql://`** — NOT `postgresql+asyncpg://`. asyncpg's `create_pool()` rejects SQLAlchemy dialect prefixes
4. **LREM uses original raw bytes** — never re-serialize the parsed job dict before calling `LREM`; JSON key ordering differences cause 0 matches
5. **Prometheus instrumentation must happen in `create_app()`**, not the lifespan — `ASGITransport` in tests does not trigger ASGI lifespan events
6. **`NEXT_PUBLIC_API_URL` is baked at Next.js build time** — requires a dashboard image rebuild to change. On EC2/production set it to the public HTTPS gateway URL (e.g. `https://api-radiant.bigsteptech.in`), not `localhost:8000`
11. **Argon2 hashes in `.env` must be single-quoted** — Docker Compose treats unquoted `$` as variable references; argon2 hashes start with `$argon2id$v=$m=$p=...` which gets silently mangled to an unrecognisable string, causing `UnknownHashError` on every login. Always write: `AUTH_ADMIN_PASSWORD_HASH='$argon2id$...'`
7. **`services/dashboard` is excluded from the uv workspace** — use `npm install` / `npm test` inside that directory
8. **No Alembic** — init scripts in `infra/postgres/*/init/` run once on first volume creation; `infra/postgres/ledger/migrations/` scripts must be applied manually when upgrading existing volumes. `make destroy && make up` always produces a fully up-to-date schema.
9. **Alpine images are explicitly rejected** — use `python:3.12-slim-bookworm`; musl libc is incompatible with pynetdicom/psycopg2
10. **Single uvicorn worker only** — `configure_logging()` is called at module level, which is safe only with one worker; adding `--workers N` would require moving it into the lifespan

## Shared Package Reference

| Module | Purpose |
|---|---|
| `shared.settings.BaseAppSettings` | Base pydantic-settings class |
| `shared.logging.configure_logging()` | structlog JSON setup |
| `shared.health.make_health_router()` | `/health` endpoint factory |
| `shared.metrics.make_instrumentator()` | Prometheus instrumentator factory |
| `shared.middleware.RequestContextMiddleware` | X-Request-ID binding, structlog context |
| `shared.crypto` | AES-256-GCM encrypt/decrypt for PHI at rest |
| `shared.study_status.StudyStatus` | Canonical pipeline state enum |
| `shared.queue_names` | Redis queue name constants (single source of truth) |
| `shared.event_publisher.publish_study_status()` | Fire-and-forget webhook publisher |
