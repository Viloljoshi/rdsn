---
title: "feat: DICOM SaaS Phase 1 — Infrastructure Foundation"
type: feat
status: completed
date: 2026-03-30
origin: docs/brainstorms/2026-03-28-dicom-saas-implementation-requirements.md
---

# feat: DICOM SaaS Phase 1 — Infrastructure Foundation

## Overview

Bootstrap the monorepo at `/Users/bigstep/Documents/dicom-platform/` with a fully-working Docker Compose development stack, a shared Python packages library, and a skeleton FastAPI Gateway service. This is the foundation every subsequent phase builds on. Nothing about the DICOM processing pipeline is implemented here — only infrastructure, tooling, and the skeleton that proves the stack composes correctly.

## Problem Frame

A greenfield HIPAA-compliant SaaS platform has no code yet. The first deliverable is a local development environment where a single `make up` starts the entire infrastructure stack (MinIO, Valkey/Redis, two PostgreSQL instances, Prometheus, Grafana), a skeleton FastAPI Gateway is reachable on port 8000, and all services pass health checks. This unblocks every subsequent phase.

(see origin: `docs/brainstorms/2026-03-28-dicom-saas-implementation-requirements.md`)

## Requirements Trace

**Infrastructure**
- R1. Monorepo skeleton with root `docker-compose.yml`, `services/` directory, uv workspace, `.env.example`
- R2. Docker Compose stack: MinIO (3 buckets pre-created), Valkey, PostgreSQL × 2, Prometheus, Grafana — all healthy

**Gateway Service**
- R3. Skeleton FastAPI Gateway: `/health/live`, `/health/ready`, `/metrics` endpoints

**Tooling**
- R4. Makefile targets: `up`, `down`, `logs`, `migrate`, `test`

**Service Standards**
- R5. Multi-stage Dockerfiles: builder stage + slim runtime for each service
- R53. All services expose `/metrics` in Prometheus exposition format from day one

## Scope Boundaries

- No DICOM protocol, anonymisation, or restoration logic in this phase
- No authentication or JWT middleware — that is Phase 2
- No application database migrations beyond schema creation for empty databases
- No Next.js/Admin Dashboard frontend
- No Kubernetes manifests — Docker Compose only in this phase
- Prometheus and Grafana are wired up but dashboards are empty stubs (populated in Phase 10)

## Context & Research

### Relevant Code and Patterns

- No existing service code — greenfield build
- Plan naming convention from existing docs: `docs/plans/YYYY-MM-DD-NNN-<type>-<slug>-plan.md`
- Architecture frozen in: `docs/brainstorms/2026-03-28-dicom-saas-implementation-requirements.md`

### Institutional Learnings

- No `docs/solutions/` directory exists yet. Establish one as implementation begins.

### External References (verified 2026-03)

- **uv workspaces**: https://docs.astral.sh/uv/concepts/projects/workspaces/
- **uv + Docker**: https://docs.astral.sh/uv/guides/integration/docker/ — `--package`, `--frozen`, `--no-dev` flags
- **FastAPI lifespan**: https://fastapi.tiangolo.com/advanced/events/ — `@app.on_event` is deprecated; use `lifespan` only
- **prometheus-fastapi-instrumentator v7.1.0** (March 2025): https://github.com/trallnag/prometheus-fastapi-instrumentator
- **structlog v24+**: https://www.structlog.org/en/stable/ — `contextvars` for per-request HIPAA audit correlation
- **MinIO healthcheck**: `mc ready local` (curl was removed from the MinIO official image; see minio/minio#18389)
- **Valkey vs Redis**: Valkey 8 is BSD 3-clause; Redis 7.4+ changed to RSALv2/SSPLv1; AWS ElastiCache and Google Memorystore have already migrated to Valkey
- **Hynek Schlawack - Production-ready Python Docker with uv**: https://hynek.me/articles/docker-uv/

## Key Technical Decisions

- **`uv` workspaces over Poetry**: Single `uv.lock` at the workspace root covers all services. `--package` flag in Dockerfiles installs only the target service's dependencies, keeping images lean. Poetry's monorepo support requires third-party plugins and produces per-package lockfiles that drift.

- **Valkey 8 instead of Redis**: Redis 7.4+ is no longer BSD-licensed. Valkey is the Linux Foundation fork maintaining BSD 3-clause. AWS and Google have already migrated their managed offerings. Valkey is API-compatible with Redis 7.2 — no application code changes required when switching later.

- **`python:3.12-slim-bookworm` base image (not Alpine)**: Alpine uses musl libc, which causes binary incompatibilities with compiled Python packages (psycopg2, numpy, pynetdicom). Not suitable for this stack. The deprecated `tiangolo/uvicorn-gunicorn-fastapi` images must not be used (officially deprecated 2024).

- **`lifespan` context manager only (no `@app.on_event`)**: FastAPI deprecated `@app.on_event("startup")` and `on_shutdown`. The `lifespan` parameter is the only supported lifecycle pattern. Mixing both in the same app prevents event handlers from firing.

- **`structlog` with `contextvars` for logging**: For HIPAA audit correlation, every log line must carry a `request_id`, `org_id`, and action type without manually threading them through every function call. `structlog.contextvars` binds these once per request. `python-json-logger` has no equivalent for async code.

- **Two separate PostgreSQL instances** (`db-ledger`, `db-audit`): Cleaner isolation than two databases on one instance. Each gets its own named volume, credentials, and init scripts. The audit database uses `internal: true` network — cannot be reached from the gateway directly, only from the audit-log service (Phase 8).

- **Explicit named Docker networks with `internal: true` on backend**: Prevents database containers from reaching the internet. The `backend` network is internal-only; only the gateway joins both `frontend` and `backend`.

- **MinIO `mc` init container over Bitnami image or baked-in scripts**: The Bitnami MinIO image diverges from the official image in ways that may interfere with compliance scanning. The `mc` init container pattern is clean — MinIO container is unchanged, init exits on success.

- **Exec-form CMD in all Dockerfiles**: Shell-form CMD spawns a shell as PID 1 which does not forward SIGTERM, bypassing the `lifespan` cleanup (connection pool teardown, audit log flush). All CMD entries must be JSON arrays.

- **Two-endpoint health model** (`/health/live`, `/health/ready`): Liveness only checks that the process is alive. Readiness checks external dependencies (Postgres, Valkey). Kubernetes and Docker Compose use different endpoints for restart vs. traffic-removal decisions.

## Open Questions

### Resolved During Planning

- **Valkey vs Redis**: Valkey 8 (`valkey/valkey:8-alpine`). API-compatible with Redis 7.2. BSD 3-clause license. Used everywhere Redis was specified in requirements.
- **PostgreSQL topology**: Two separate instances (not one instance with two databases). Cleaner credential isolation; volume-per-instance; each network-restricted independently.
- **Python packaging tool**: `uv` workspaces. Faster resolution, single lockfile, first-class Docker support.
- **Monorepo root**: `/Users/bigstep/Documents/dicom-platform/` (user decision)

### Deferred to Implementation

- **MinIO server-side encryption (SSE-KMS)**: Requires an external KMS key. Deferred to Phase 5 (Secure Ledger) when key management is in scope.
- **PostgreSQL `pgaudit` extension**: Init SQL will include a placeholder; actual `pgaudit` configuration belongs to Phase 8 (Audit Log Service).
- **Exact Prometheus metric names and labels**: Skeleton exposes default HTTP metrics from `prometheus-fastapi-instrumentator`. Custom business metrics (per-tenant study counters, etc.) are defined in Phase 4+.
- **Grafana dashboard JSON content**: Dashboards are provisioned via the file provider but contain only placeholder stubs. Real dashboards are Phase 10 scope.
- **Redis dead-letter queue strategy**: `BRPOP` job queues are Phase 3 scope. Valkey config in this phase sets `appendonly yes` and `maxmemory-policy noeviction` for queue safety.

## High-Level Technical Design

> *This illustrates the intended approach and is directional guidance for review, not implementation specification. The implementing agent should treat it as context, not code to reproduce.*

### Docker Compose Network Topology

```
                     ┌─────────────────────────────────────────────────────┐
                     │  dicom-platform (Docker Compose project)             │
                     │                                                       │
   Host port 8000 ───┤  ┌─────────────────┐   frontend + backend networks  │
                     │  │  gateway:8000   ├──┐                              │
                     │  │  (FastAPI)      │  │  ┌──────────────────────┐   │
                     │  └─────────────────┘  ├─►│  db-ledger:5432      │   │
                     │                       │  │  (postgres:17-alpine) │   │
   Host port 9090 ───┤  ┌─────────────────┐  │  └──────────────────────┘   │
                     │  │  prometheus:9090│  │                              │
                     │  │                 │  │  ┌──────────────────────┐   │
   Host port 3000 ───┤  │  grafana:3000   │  ├─►│  db-audit:5432       │   │
                     │  └─────────────────┘  │  │  (postgres:17-alpine) │   │
                     │        ↑ scrapes       │  └──────────────────────┘   │
                     │        │               │                              │
                     │  ┌─────┴───────────┐  │  ┌──────────────────────┐   │
                     │  │  All services   │  ├─►│  valkey:6379         │   │
                     │  │  /metrics       │  │  │  (valkey:8-alpine)   │   │
                     │  └─────────────────┘  │  └──────────────────────┘   │
                     │                       │                              │
   Host port 9000 ───┤  ┌─────────────────┐  │  ┌──────────────────────┐   │
   Host port 9001 ───┤  │  minio:9000/9001├──┴─►│  minio-init (one-    │   │
                     │  │  (+ mc init)    │      │  shot bucket create) │   │
                     │  └─────────────────┘      └──────────────────────┘   │
                     │                                                       │
                     │  Networks:                                            │
                     │    frontend  — gateway ↔ host                        │
                     │    backend   — gateway, db-ledger, db-audit, valkey  │
                     │                (internal:true — no internet egress)  │
                     │                (gateway has no db-audit conn Phase 1) │
                     │    storage   — gateway, minio                        │
                     │    monitoring — prometheus, grafana, all services    │
                     └─────────────────────────────────────────────────────┘
```

### Monorepo Layout

```
dicom-platform/
├── pyproject.toml               # uv workspace root [tool.uv.workspace]
├── uv.lock                      # single lockfile for all workspace members
├── .python-version              # 3.12
├── .env.example                 # all env vars with placeholder values
├── .gitignore
├── docker-compose.yml           # full dev stack
├── Makefile                     # up / down / logs / migrate / test
│
├── infra/
│   ├── prometheus/
│   │   └── prometheus.yml       # scrape_configs for gateway + future services
│   ├── grafana/
│   │   ├── provisioning/
│   │   │   ├── datasources/
│   │   │   │   └── prometheus.yaml
│   │   │   └── dashboards/
│   │   │       └── provider.yaml
│   │   └── dashboards/
│   │       └── README.md        # placeholder; real dashboards in Phase 10
│   └── postgres/
│       ├── ledger/init/
│       │   └── 01_schema.sql    # CREATE EXTENSION, placeholder tables
│       └── audit/init/
│           └── 01_schema.sql    # CREATE EXTENSION, placeholder tables
│
├── packages/
│   └── shared/
│       ├── pyproject.toml
│       └── shared/
│           ├── __init__.py
│           ├── logging.py       # configure_logging() using structlog
│           ├── health.py        # make_health_router() factory
│           ├── metrics.py       # make_instrumentator() factory
│           ├── middleware.py    # RequestContextMiddleware (request_id binding)
│           └── settings.py     # BaseAppSettings(BaseSettings) base class
│
└── services/
    └── gateway/
        ├── pyproject.toml       # depends on: shared, fastapi, uvicorn, asyncpg, redis
        ├── Dockerfile           # multi-stage: builder (uv) + runtime (slim)
        └── app/
            ├── __init__.py
            ├── main.py          # create_app() factory, lifespan
            ├── config.py        # GatewaySettings(BaseAppSettings)
            └── routers/
                └── health.py    # mounts shared health router
```

## Implementation Units

---

- [ ] **Unit 1: Repository Initialization**

**Goal:** Create the monorepo root at `/Users/bigstep/Documents/dicom-platform/`, initialize git, configure uv workspace, add `.gitignore` and `.python-version`.

**Requirements:** R1

**Dependencies:** None

**Files:**
- Create: `/Users/bigstep/Documents/dicom-platform/pyproject.toml`
- Create: `/Users/bigstep/Documents/dicom-platform/.python-version`
- Create: `/Users/bigstep/Documents/dicom-platform/.gitignore`
- Create: `/Users/bigstep/Documents/dicom-platform/.env.example`
- Create: `/Users/bigstep/Documents/dicom-platform/packages/shared/pyproject.toml`
- Create: `/Users/bigstep/Documents/dicom-platform/services/gateway/pyproject.toml`

**Approach:**
- Root `pyproject.toml` declares `[tool.uv.workspace]` with `members = ["packages/*", "services/*"]`. No `[project]` section at the root — the workspace root is not itself a package. Add a comment: `# Requires uv >= 0.4.0 — [dependency-groups] in a workspace root without [project] is not supported in older versions`. Pin uv in CI to `>=0.4.0` or specify it in a `.tool-versions` / `mise.toml` file.
- `[dependency-groups]` in the root covers shared dev deps: `pytest`, `pytest-asyncio`, `httpx`, `ruff`, `mypy`.
- `packages/shared/pyproject.toml` declares `shared` as a package with deps: `fastapi>=0.115`, `structlog>=24`, `prometheus-fastapi-instrumentator>=7.1`, `prometheus-client>=0.20`, `pydantic-settings>=2`.
- `services/gateway/pyproject.toml` depends on `shared` via `[tool.uv.sources] shared = { workspace = true }`, plus `uvicorn[standard]>=0.30`, `asyncpg>=0.29`, `redis>=5`.
- `.env.example` contains all env vars with safe placeholder values (never real secrets). Include: `MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD`, `LEDGER_DB_USER`, `LEDGER_DB_PASSWORD`, `AUDIT_DB_USER`, `AUDIT_DB_PASSWORD`, `VALKEY_PASSWORD`, `GRAFANA_ADMIN_USER`, `GRAFANA_ADMIN_PASSWORD`, `LOG_LEVEL=INFO`, `ENV=development`. Each var must have a comment. **`VALKEY_PASSWORD` must be alphanumeric only** (e.g. generated with `openssl rand -hex 32`) — special characters (`/`, `+`, `=`, spaces, `$`) in an unquoted shell `--requirepass $VALKEY_PASSWORD` argument will break the Valkey startup command. Use Docker Secrets (out of Phase 1 scope) to remove this restriction in production.
- `.gitignore` must include: `.env`, `__pycache__`, `.venv`, `*.pyc`, `.uv`, `node_modules`, `*.egg-info`.

**Patterns to follow:**
- uv workspace docs: workspace root has no `[project]`, only `[tool.uv.workspace]`
- `.env.example` pattern: every env var present, no real values, committed to git; `.env` is gitignored

**Test scenarios:**
- Happy path: `uv sync` at the workspace root installs all deps and creates `uv.lock`
- Happy path: `uv sync --package gateway` installs only the gateway and its deps
- Edge case: Adding a future service package to `services/new-service/pyproject.toml` is automatically discovered by the `members = ["services/*"]` glob without modifying the root `pyproject.toml`

**Verification:**
- `uv sync` exits 0 and `uv.lock` is present at workspace root
- `uv run --package gateway python -c "import shared; import app"` imports without error
- All env vars in `.env.example` are documented with a comment explaining their purpose

---

- [ ] **Unit 2: Shared Package (`packages/shared`)**

**Goal:** Implement the shared library that every service will import: structured logging, health router factory, Prometheus metrics factory, request context middleware, and base settings class.

**Requirements:** R3, R53

**Dependencies:** Unit 1 (workspace must exist)

**Files:**
- Create: `packages/shared/shared/__init__.py`
- Create: `packages/shared/shared/settings.py`
- Create: `packages/shared/shared/logging.py`
- Create: `packages/shared/shared/health.py`
- Create: `packages/shared/shared/metrics.py`
- Create: `packages/shared/shared/middleware.py`
- Create: `packages/shared/tests/__init__.py`
- Create: `packages/shared/tests/test_health.py`
- Create: `packages/shared/tests/test_middleware.py`

**Package namespace note:** `packages/shared/` is the distribution root (contains `pyproject.toml`); `packages/shared/shared/` is the Python package directory. When installed as a workspace dependency, the importable name is `shared`. So `packages/shared/shared/logging.py` is imported as `from shared.logging import configure_logging`. The double `shared/` is correct and intentional.

**Approach:**
- `settings.py`: `BaseAppSettings(BaseSettings)` using Pydantic Settings v2. Fields: `env: str`, `log_level: str`, `service_name: str`. Source order: env vars, then `.env` file. Mark all fields as `model_config = SettingsConfigDict(env_file=".env", extra="ignore")`.
- `logging.py`: `configure_logging(level: str, service_name: str) -> None`. Uses `structlog` with `merge_contextvars`, UTC timestamps (`fmt="iso", utc=True`), and `JSONRenderer()` as the final processor. Stdlib logging (uvicorn, sqlalchemy) is routed through `ProcessorFormatter`. Must include HIPAA note: never bind PHI fields to context.
- `health.py`: `make_health_router(service_name: str, checks: dict[str, Callable[[], Awaitable[bool]]] = {}) -> APIRouter`. Returns a router with `GET /health/live` (liveness — returns 200, never checks deps) and `GET /health/ready` (readiness — calls each check coroutine, returns 200 if all pass, 503 if any fail). Check callables are injected so services provide their own dependency probes.
- `metrics.py`: `make_instrumentator(service_name: str, subsystem: str) -> Instrumentator`. Creates a `prometheus-fastapi-instrumentator` with `excluded_handlers=["/health/live", "/health/ready", "/metrics"]`, `metric_namespace="dicom_platform"`, `metric_subsystem=subsystem`. The caller calls `instrumentator.instrument(app)` and then `instrumentator.expose(app, include_in_schema=False)` inside lifespan.
- `middleware.py`: `RequestContextMiddleware(BaseHTTPMiddleware)`. On each request: calls `structlog.contextvars.clear_contextvars()`, binds `request_id` (from `X-Request-ID` header or new UUID4), `method`, `path`. Does NOT log query strings (may contain PHI). Logs `request_completed` with `status_code` after response. Adds `X-Request-ID` to the response headers.

**Patterns to follow:**
- structlog `contextvars` integration for async-safe per-request context
- FastAPI `APIRouter` factory pattern — the factory returns a router that the caller mounts

**Test scenarios:**
- Happy path (`test_health.py`): `make_health_router("test")` — `GET /health/live` returns `{"status": "ok", "service": "test"}`
- Happy path: `GET /health/ready` with no checks registered returns 200
- Error path: `GET /health/ready` with one check that raises returns 503 with `{"status": "degraded", ...}`
- Edge case: Two checks — one passes, one fails — response is 503 with partial `checks` dict
- Happy path (`test_middleware.py`): Middleware binds a `request_id` to structlog context and echoes it in `X-Request-ID` response header
- Happy path: When `X-Request-ID` is present in request, it is preserved (not replaced)
- Edge case: Middleware clears context between requests (no context leak across concurrent requests)

**Verification:**
- `uv run pytest packages/shared/tests/` exits 0 with all tests passing
- `structlog.contextvars.get_contextvars()` inside a request handler contains `request_id`, `method`, `path`
- `GET /health/ready` with a failing check returns HTTP 503

---

- [ ] **Unit 3: FastAPI Gateway Skeleton**

**Goal:** Implement the `gateway` service as a working FastAPI application: factory function, lifespan, health endpoints, Prometheus metrics endpoint, and structured logging.

**Requirements:** R3, R5, R53

**Dependencies:** Unit 2 (shared package must be complete)

**Files:**
- Create: `services/gateway/app/__init__.py`
- Create: `services/gateway/app/config.py`
- Create: `services/gateway/app/main.py`
- Create: `services/gateway/app/routers/__init__.py`
- Create: `services/gateway/app/routers/health.py`
- Create: `services/gateway/Dockerfile`
- Create: `services/gateway/tests/__init__.py`
- Create: `services/gateway/tests/test_main.py`

**Approach:**
- `config.py`: `GatewaySettings(BaseAppSettings)` adds `database_url: str`, `redis_url: str`. Both have defaults pointing to Docker Compose service names (`postgresql://...@db-ledger/alias_ledger`, `redis://valkey:6379/0`). (Use plain `postgresql://` — not `postgresql+asyncpg://`. The `+asyncpg` suffix is a SQLAlchemy DSN prefix; `asyncpg.connect()` does not accept it and SQLAlchemy is not in the gateway's Phase 1 dependencies. Phase 2 can revisit if an ORM is introduced.)
- `main.py`: `create_app() -> FastAPI`. `configure_logging()` must be called at module level — immediately after `GatewaySettings()` is instantiated, before `create_app()` is defined — so that uvicorn startup log lines (bind address, worker count) pass through structlog before the ASGI app accepts any request. The `lifespan` context manager instruments Prometheus and exposes `/metrics`. The app adds `RequestContextMiddleware`. In production (`settings.env == "production"`), `docs_url=None, redoc_url=None`. The function `app = create_app()` at module level is the ASGI entry point.
- `routers/health.py`: Mounts the router returned by `make_health_router("gateway")`. No external dependency checks yet (DB and Valkey connections are Phase 2).
- `Dockerfile`: Two stages. Builder stage uses `ghcr.io/astral-sh/uv` to install `uv`, then copies workspace files (`COPY pyproject.toml uv.lock .python-version ./`, `COPY packages/ packages/`, `COPY services/gateway/ services/gateway/`) before running `uv sync --frozen --no-dev --package gateway`. (These COPY steps are required — uv sync needs pyproject.toml, uv.lock, and source files to be present before it runs.) Runtime stage: `python:3.12-slim-bookworm`, non-root user (uid=10001, gid=10001), `WORKDIR /app`, `ENV PATH=/app/.venv/bin:$PATH`, copies `/app/.venv` from builder (`COPY --from=builder /app/.venv /app/.venv`), copies `services/gateway/app` to `/app/app` (`COPY services/gateway/app /app/app`). CMD is exec form: `["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]`. Build context is the workspace root (`context: .`) so the full workspace is available for `uv sync`.

**Technical design (directional):**

```
# Intended structure of main.py (directional, not specification)

from contextlib import asynccontextmanager
from fastapi import FastAPI
from shared.logging import configure_logging
from shared.metrics import make_instrumentator
from shared.middleware import RequestContextMiddleware
from .config import GatewaySettings

settings = GatewaySettings()
configure_logging(level=settings.log_level, service_name=settings.service_name)  # module-level: safe for single-worker uvicorn only
# if --workers N is introduced, move configure_logging() into lifespan so it fires per-worker after fork
instrumentator = make_instrumentator(service_name="gateway", subsystem="gateway")

@asynccontextmanager
async def lifespan(app):
    # configure_logging() is called at module level, not here — see note in Approach above
    instrumentator.expose(app, include_in_schema=False)
    yield
    # future: close db_pool, redis client

def create_app() -> FastAPI:
    app = FastAPI(
        title="DICOM Platform — API Gateway",
        lifespan=lifespan,
        docs_url=None if settings.env == "production" else "/docs",
    )
    instrumentator.instrument(app)
    app.add_middleware(RequestContextMiddleware)
    app.include_router(health_router)
    return app

app = create_app()
```

**Patterns to follow:**
- Application factory `create_app()` pattern for testability — tests call `create_app()` to get a fresh instance
- `TestClient` from `httpx` for async FastAPI tests (not the sync `starlette.testclient.TestClient`)

**Test scenarios:**
- Happy path (`test_main.py`): `GET /health/live` returns 200 with `{"status": "ok", "service": "gateway"}`
- Happy path: `GET /health/ready` returns 200 (no deps checked yet in Phase 1)
- Happy path: `GET /metrics` returns 200 with `Content-Type: text/plain; version=0.0.4` (Prometheus exposition format). **Note:** this test must use `TestClient` as a context manager (`with TestClient(app) as client:`) or `httpx.AsyncClient` with the app lifespan, so that `instrumentator.expose()` runs inside `lifespan` before the request is made. A bare `TestClient(app).get("/metrics")` skips the lifespan and the `/metrics` route will not exist.
- Error path: `GET /nonexistent` returns 404 with structured JSON error body
- Integration: Response headers contain `X-Request-ID` on all responses
- Edge case: `/metrics` is not listed in `/docs` schema (verify `include_in_schema=False` is effective)

**Verification:**
- `uv run pytest services/gateway/tests/` exits 0
- `docker build --target runtime -t gateway:test .` from workspace root exits 0 and image size is < 300 MB
- `docker run --rm -p 8000:8000 gateway:test` then `curl localhost:8000/health/live` returns `{"status":"ok"}`

---

- [ ] **Unit 4: Docker Compose Infrastructure Stack**

**Goal:** Write the root `docker-compose.yml` that starts all infrastructure services (MinIO, minio-init, Valkey, db-ledger, db-audit, Prometheus, Grafana) and the gateway service, with correct healthchecks, dependency ordering, and named networks.

**Requirements:** R2, R5

**Dependencies:** Unit 3 (gateway Dockerfile must exist to be built by Compose)

**Files:**
- Create: `docker-compose.yml`
- Create: `infra/postgres/ledger/init/01_schema.sql`
- Create: `infra/postgres/audit/init/01_schema.sql`

**Approach:**
- Service: `minio` — image `quay.io/minio/minio:RELEASE.2025-04-22T22-12-26Z`. Healthcheck uses `mc ready local` (curl is absent from the official image). Exposes ports 9000 (API) and 9001 (console). Joins `storage` network. Named volume `minio_data`.
- Service: `minio-init` — image `quay.io/minio/mc:RELEASE.2025-03-12T17-29-24Z`. Runs the following `&&`-chained command: `mc alias set local http://minio:9000 $MINIO_ROOT_USER $MINIO_ROOT_PASSWORD && mc mb --ignore-existing local/originals && mc mb --ignore-existing local/anonymised && mc mb --ignore-existing local/processed`. (Commands are `&&`-chained: any failure aborts the chain and the container exits non-zero. This is intentional — if the alias setup or any `mc mb` call fails, the failure is surfaced immediately. **Verify `--ignore-existing` is a valid flag for `mc mb` in the pinned release before implementing.** If absent, replace each `mc mb --ignore-existing local/<bucket>` with `mc ls local/<bucket> > /dev/null 2>&1 || mc mb local/<bucket>` — do NOT use `|| true` as it suppresses connectivity failures. Note: MinIO buckets are private by default — no `mc anonymous set none` is needed. Per-service IAM credentials with scoped bucket policies are Phase 5 scope.) `depends_on: minio: condition: service_healthy`. `restart: "no"` (init containers must not restart — if this container fails, let the operator investigate rather than retry silently). Exits 0 on success.
- Service: `valkey` — image `valkey/valkey:8-alpine`. Command includes `--requirepass $VALKEY_PASSWORD --appendonly yes --maxmemory-policy noeviction --maxmemory 256mb`. (`maxmemory 256mb` provides a dev-environment ceiling — without it, `noeviction` offers no protection and Valkey will grow until the host OOM-kills it. Phase 3 should tune or remove this limit when proper queue depth management is in place.) Healthcheck: `test: ["CMD-SHELL", "valkey-cli --no-auth-warning -a $$VALKEY_PASSWORD ping"]`, `interval: 5s`, `timeout: 5s`, `retries: 5`, `start_period: 10s`. (Exec-form `CMD` arrays do not expand shell variables — `$VALKEY_PASSWORD` would be passed as a literal string, failing auth. `CMD-SHELL` with `$$VALKEY_PASSWORD` causes Docker Compose to pass `$VALKEY_PASSWORD` to the shell for expansion. Note: the password value remains visible in `docker inspect Config.Env` — environment variables are always stored in container metadata. To avoid this entirely, use Docker secrets rather than env vars; that is out of scope for Phase 1 dev.) Joins `backend` network. Named volume `valkey_data`.
- Service: `db-ledger` — image `postgres:17-alpine`. Init volume mount: `./infra/postgres/ledger/init:/docker-entrypoint-initdb.d:ro`. Healthcheck: `test: ["CMD-SHELL", "pg_isready -U $$LEDGER_DB_USER -d alias_ledger"]` (CMD-SHELL for consistent variable expansion; `pg_isready` does not accept a password argument so only the username is referenced here). Joins `backend` network. Named volume `ledger_data`. `stop_grace_period: 90s`.
- Service: `db-audit` — image `postgres:17-alpine`. Init volume mount: `./infra/postgres/audit/init:/docker-entrypoint-initdb.d:ro`. Healthcheck: `test: ["CMD-SHELL", "pg_isready -U $$AUDIT_DB_USER -d audit_log"]`. Joins `backend` network (consider `internal: true` in a future phase when audit-log service is separate). Named volume `audit_data`. `stop_grace_period: 90s`.
- Service: `prometheus` — image `prom/prometheus:v2.53.5` (**verify this exact tag exists on Docker Hub before implementing** — if `v2.53.5` is absent, use the highest available `v2.53.x` patch, e.g. `v2.53.3`; do not substitute an arbitrary latest tag as this would break reproducibility). Config file: `./infra/prometheus/prometheus.yml`. Named volume `prometheus_data`. Joins `monitoring` network.
- Service: `grafana` — image `grafana/grafana:12.3.6-security-01`. Provisioning volumes: `./infra/grafana/provisioning:/etc/grafana/provisioning:ro`, `./infra/grafana/dashboards:/var/lib/grafana/dashboards:ro`. Named volume `grafana_data`. Joins `monitoring` network. `depends_on: prometheus`.
- Service: `gateway` — built from workspace root with `context: .`, `dockerfile: services/gateway/Dockerfile`, `target: runtime`. `depends_on: db-ledger: condition: service_healthy`, `valkey: condition: service_healthy`, `minio-init: condition: service_completed_successfully`. (`minio-init` is a one-shot bucket-creation container; `service_completed_successfully` is the correct condition for init containers that exit 0. `service_healthy` is for long-running services only. `db-audit` is intentionally excluded — the gateway has no db-audit connection in Phase 1; add it back in Phase 8 when the audit-log service is introduced.) Joins `frontend`, `backend`, `storage`, `monitoring` networks. Port `8000:8000`.
- Networks: `frontend` (bridge), `backend` (bridge, `internal: true`), `storage` (bridge), `monitoring` (bridge).

**Init SQL approach:**
- `infra/postgres/ledger/init/01_schema.sql`: `CREATE EXTENSION IF NOT EXISTS pgcrypto;` + placeholder comment block for Phase 5 tables.
- `infra/postgres/audit/init/01_schema.sql`: `CREATE EXTENSION IF NOT EXISTS pgcrypto;` + placeholder comment block for Phase 8 tables.

**Test scenarios:**
- Happy path: `docker compose up -d` brings all services to healthy state within 120 seconds
- Happy path: `docker compose ps` shows all services as `healthy` (not just `running`)
- Integration: `minio-init` exits 0 and three buckets (`originals`, `anonymised`, `processed`) exist in MinIO
- Integration: `curl localhost:8000/health/ready` returns 200 after stack is healthy
- Edge case: `docker compose up -d` a second time (volumes already exist) — no errors, no data loss
- Edge case: Stopping and restarting `db-ledger` causes gateway readiness check to degrade, then recover

**Verification:**
- `make up` brings the stack up with all services healthy
- `docker compose run --rm minio-init mc ls local` shows three buckets (`mc` is not bundled in the MinIO server image; use the init container image to run mc commands)
- `curl localhost:9090/-/ready` returns 200 (Prometheus is ready)
- `curl localhost:3000/api/health` returns 200 (Grafana is healthy)

---

- [ ] **Unit 5: Infrastructure Configuration Files**

**Goal:** Write all configuration files consumed by Prometheus and Grafana containers: prometheus scrape config, Grafana datasource provisioning, Grafana dashboard provider, and placeholder dashboard JSON.

**Requirements:** R2, R53

**Dependencies:** Unit 4 (directory structure implied by docker-compose.yml must exist)

**Files:**
- Create: `infra/prometheus/prometheus.yml`
- Create: `infra/grafana/provisioning/datasources/prometheus.yaml`
- Create: `infra/grafana/provisioning/dashboards/provider.yaml`
- Create: `infra/grafana/dashboards/.gitkeep`

**Approach:**
- `prometheus.yml`: Global `scrape_interval: 15s`. Scrape jobs: `prometheus` (self, localhost:9090), `gateway` (target: `gateway:8000`, path `/metrics`). Add commented-out stubs for future services (auth, anon-engine, etc.) so Phase 2+ implementers know the pattern.
- `provisioning/datasources/prometheus.yaml`: Prometheus datasource pointing at `http://prometheus:9090`, `isDefault: true`, `editable: false`.
- `provisioning/dashboards/provider.yaml`: File provider for `/var/lib/grafana/dashboards`, `disableDeletion: true`, `allowUiUpdates: false`.
- `infra/grafana/dashboards/.gitkeep`: Tracks the empty directory in git. Real dashboard JSONs go here in Phase 10.

**Test scenarios:**
- Happy path: After `make up`, Prometheus UI at `localhost:9090/targets` shows `gateway` target as `UP`
- Happy path: Grafana data source page shows Prometheus connected (green check)
- Edge case: No dashboard JSON files yet — Grafana starts without error (empty dashboards directory is valid)

**Verification:**
- `localhost:9090/targets` shows gateway target as UP with recent scrape
- Grafana starts without provisioning errors in container logs

---

- [ ] **Unit 6: Makefile**

**Goal:** Provide developer-facing Makefile targets that abstract all common operations.

**Requirements:** R4

**Dependencies:** Unit 4 (docker-compose.yml must exist)

**Files:**
- Create: `Makefile`

**Approach:**

| Target | Behaviour |
|---|---|
| `make up` | `docker compose up -d --build` |
| `make down` | `docker compose down` |
| `make destroy` | `docker compose down -v` (destroys volumes — data loss warning in help text) |
| `make logs` | `docker compose logs -f` |
| `make logs service=gateway` | `docker compose logs -f gateway` |
| `make test` | `uv run pytest packages/ services/ -v` |
| `make migrate` | Placeholder that prints "No migrations yet — run Alembic from each service". Will be populated in Phase 2. |
| `make lint` | `uv run ruff check . && uv run mypy packages/ services/` |
| `make help` | Prints all targets with descriptions |

- Use `.PHONY` for all targets
- `SHELL := /bin/bash` at the very top of the Makefile (before any variable declarations) — prevents silent bypass of the destroy prompt on macOS systems where `/bin/sh` is not bash
- `COMPOSE_PROJECT_NAME ?= dicom-platform` at the top (prevents name collisions)
- `make destroy` safety: use `@[ "$${FORCE}" = "1" ] || (read -p "This destroys all data. Continue? [y/N] " ans && [ "$$ans" = "y" ])` — the `FORCE=1` escape allows CI teardown (`make destroy FORCE=1`) without hanging on the interactive prompt

**Test scenarios:**
- Happy path: `make help` prints all targets without error
- Happy path: `make up` brings stack up (delegates to docker compose)
- Edge case: `make logs service=nonexistent` passes the service name through to docker compose (which returns an error); Makefile does not swallow errors

**Verification:**
- `make help` exits 0 and lists all targets
- `make up && make down` round-trips without error

---

## System-Wide Impact

- **Interaction graph:** No callbacks, middleware observers, or event handlers beyond the gateway's `RequestContextMiddleware`. All services are containers — the interaction surface is Docker Compose networking.
- **Error propagation:** Container startup failures propagate via Docker Compose `depends_on condition: service_healthy`. If a dependency never becomes healthy, dependent services keep restarting (`restart: on-failure`). Developers will see this in `make logs`.
- **State lifecycle risks:** Named volumes persist across `make down`. Data is only destroyed with `make destroy`. The `minio-init` container uses `--ignore-existing` so it is safe to re-run against an existing bucket.
- **API surface parity:** This phase establishes no application API. The only external surface is `/health/live`, `/health/ready`, `/metrics`. These must remain stable across all phases.
- **Integration coverage:** The key cross-layer integration that unit tests alone will not prove: the gateway's Dockerfile `uv sync --package gateway` correctly resolves the `shared` workspace dependency and the resulting image imports without error. This is verified by the Dockerfile build test in Unit 3.
- **Unchanged invariants:** Architecture diagram topology (zones, components, flows) frozen in the architecture plan is not changed by this implementation phase.

## Risks & Dependencies

| Risk | Mitigation |
|---|---|
| `mc ready local` healthcheck in MinIO fails on a future MinIO image update that changes the healthcheck CLI | Pin to a specific `RELEASE.*` date tag in docker-compose.yml and update deliberately |
| `uv.lock` out of sync in Dockerfile causes build failure (`--frozen` flag) | Add `uv lock --check` as a CI pre-check before building images |
| `minio-init` races against MinIO readiness on slow machines | `depends_on: condition: service_healthy` with `start_period: 15s` on MinIO healthcheck provides the buffer |
| `backend` network with `internal: true` prevents gateway from making outbound HTTP calls to services on that network during Phase 2 JWT validation against an external IdP | Phase 2 plan must evaluate whether the auth service joins `frontend` or `backend` network |
| Valkey `maxmemory-policy noeviction` causes OOM if queue depth grows unbounded without workers | Phase 3 must set `maxmemory` to a safe limit and implement dead-letter queue handling |
| Docker BuildKit not enabled by default on some macOS Docker Desktop versions | Add `DOCKER_BUILDKIT=1` to Makefile or ensure `docker-compose.yml` uses `build.target` syntax which implies BuildKit |
| `.env` file with real credentials accidentally committed | `.gitignore` must include `.env` (not just `.env.local`); CI should scan for committed secrets |
| Grafana security patch releases use a non-obvious `-security-NN` suffix | Pin to a specific tag and check release notes for `-security-02`, `-security-03` patches on each update cycle — do not rely on a floating tag |

## Documentation / Operational Notes

- The monorepo root should be `git init`-ed at `/Users/bigstep/Documents/dicom-platform/`. This directory is separate from the docs workspace.
- A `docs/` symlink or README pointer from the platform repo back to `/Users/bigstep/Documents/dicom docs/` is optional but helpful for cross-referencing architecture diagrams during implementation.
- Each new service added in future phases must: (a) have its own `pyproject.toml` in `services/<name>/`, (b) be discoverable by `members = ["services/*"]` in the root workspace, (c) expose `/metrics`, `/health/live`, `/health/ready`, (d) add a scrape target to `infra/prometheus/prometheus.yml`, and (e) join the `monitoring` network in `docker-compose.yml` so Prometheus can reach its `/metrics` endpoint. (Services that only join `backend` will appear as `DOWN` in Prometheus with no error — this is easy to miss.)
- The `COMPOSE_PROJECT_NAME=dicom-platform` ensures Docker Compose names containers predictably (`dicom-platform-gateway-1`) regardless of which directory the user runs `docker compose` from.

## Sources & References

- **Origin document:** [docs/brainstorms/2026-03-28-dicom-saas-implementation-requirements.md](../brainstorms/2026-03-28-dicom-saas-implementation-requirements.md)
- uv workspaces: https://docs.astral.sh/uv/concepts/projects/workspaces/
- uv + Docker: https://docs.astral.sh/uv/guides/integration/docker/
- FastAPI lifespan: https://fastapi.tiangolo.com/advanced/events/
- prometheus-fastapi-instrumentator: https://github.com/trallnag/prometheus-fastapi-instrumentator
- structlog: https://www.structlog.org/en/stable/contextvars.html
- MinIO healthcheck (curl removed): https://github.com/minio/minio/issues/18389
- MinIO mc init container pattern: https://banach.net.pl/posts/2025/creating-bucket-automatically-on-local-minio-with-docker-compose/
- Valkey vs Redis licensing: https://betterstack.com/community/comparisons/redis-vs-valkey/
- Python Docker best practices: https://hynek.me/articles/docker-uv/
- Docker Compose networking: https://docs.docker.com/compose/how-tos/networking/
- Grafana provisioning: https://grafana.com/docs/grafana/latest/administration/provisioning/
