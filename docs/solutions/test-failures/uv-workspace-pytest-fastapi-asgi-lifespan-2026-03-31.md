---
module: dicom-saas-platform
date: 2026-03-31
problem_type: test_failure
component: testing_framework
symptoms:
  - "ModuleNotFoundError: No module named 'tests.test_main' when running pytest from uv workspace root"
  - "Two tests/ directories with __init__.py cause pytest namespace collision across packages and services"
  - "ModuleNotFoundError: No module named 'app' after resolving namespace collision"
  - "GET /metrics returns 404 in httpx ASGITransport tests despite instrumentator.expose() being called"
root_cause: test_isolation
resolution_type: config_change
severity: high
related_components:
  - tooling
  - development_workflow
tags:
  - pytest
  - uv-workspace
  - importlib
  - conftest
  - fastapi
  - asgi-lifespan
  - httpx
  - prometheus-instrumentator
---

# uv Workspace pytest — Namespace Collision, sys.path, and FastAPI ASGI Lifespan

Both problems surfaced during Phase 1 of a greenfield DICOM SaaS monorepo build when wiring up the first `make test` run across a uv workspace with multiple service packages.

## Problem 1: Test Package Namespace Collision

Running `pytest packages/ services/ -v` from the workspace root failed when multiple workspace members each contained a `tests/` directory with an `__init__.py`.

### Symptoms

```
ModuleNotFoundError: No module named 'tests.test_main'
```

Two directories both named `tests/`, each with `__init__.py`:
- `packages/shared/tests/`
- `services/gateway/tests/`

pytest's default `prepend` import mode attempted to import both as the top-level `tests` package — the second shadowed the first.

### What Didn't Work

Adding `--import-mode=importlib` alone resolved the namespace collision but introduced a second error:

```
ModuleNotFoundError: No module named 'app'
```

Even with importlib mode, `services/gateway/` was not on `sys.path` when pytest ran from the workspace root, so `from app.main import create_app` failed inside gateway tests.

### Solution

Two changes required together.

**Root `pyproject.toml`:**
```toml
[tool.pytest.ini_options]
asyncio_mode = "auto"
addopts = "--import-mode=importlib"
```

**New file `services/gateway/conftest.py`** (one per service):
```python
import sys
from pathlib import Path

# Add the gateway service root to sys.path so `app` is importable.
# When pytest runs from the workspace root, services/gateway/ is not on sys.path,
# so `from app.main import create_app` would fail. This conftest inserts the
# service root so tests use the same import path as the Dockerfile CMD (app.main:app).
sys.path.insert(0, str(Path(__file__).parent))
```

### Why This Works

`importlib` mode gives each test module its own isolated import context, eliminating the top-level `tests` package collision. The `conftest.py` at the service root runs before any test collection in that subtree and inserts `services/gateway/` at the front of `sys.path`, so `from app.main import create_app` resolves regardless of where pytest is invoked.

### Prevention

- Set `addopts = "--import-mode=importlib"` globally at the workspace root. Never rely on pytest's default `prepend` mode when multiple workspace members share a common directory name.
- Every service added to the workspace needs its own `conftest.py` at its service root with the `sys.path.insert` pattern. Template:

```python
# services/<name>/conftest.py
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
```

- Do not use `__init__.py` in test directories if the importlib pattern above is in place — it is not needed and adds no benefit.

---

## Problem 2: httpx ASGITransport Does Not Trigger ASGI Lifespan

A FastAPI route registered inside a `lifespan` context manager returned 404 in tests that used `httpx.AsyncClient` with `ASGITransport`, because the lifespan startup event never fired.

### Symptoms

```
assert 404 == 200  # GET /metrics returned 404
```

Tests used:
```python
async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
    response = await client.get("/metrics")
```

### What Didn't Work

Wrapping `AsyncClient` in `async with` made no difference. `httpx.ASGITransport` is a raw transport that sends HTTP requests directly to the ASGI callable but does **not** emit ASGI lifespan protocol messages (`lifespan.startup` / `lifespan.shutdown`). The route registered inside lifespan was never added.

Broken code:
```python
@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    instrumentator.expose(app, include_in_schema=False)  # NEVER RUNS via ASGITransport
    yield
```

### Solution

Move `instrumentator.expose()` from `lifespan` into `create_app()`:

**Before:**
```python
@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    instrumentator.expose(app, include_in_schema=False)
    yield

def create_app() -> FastAPI:
    app = FastAPI(lifespan=lifespan)
    instrumentator.instrument(app)
    app.add_middleware(RequestContextMiddleware)
    app.include_router(health_router)
    return app
```

**After:**
```python
def create_app() -> FastAPI:
    app = FastAPI(lifespan=lifespan)
    instrumentator.instrument(app)
    instrumentator.expose(app, include_in_schema=False)  # registered eagerly
    app.add_middleware(RequestContextMiddleware)
    app.include_router(health_router)
    return app

@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    yield
    # Phase 2+: close db_pool, redis client here
```

### Why This Works

`instrumentator.expose()` calls `app.add_route()` — it just adds the `/metrics` GET endpoint. There is no requirement for it to be in lifespan; the Prometheus registry is initialised at import time. Moving `expose()` to `create_app()` means the route exists the moment the app is constructed, present for every test regardless of whether lifespan fires.

### Prevention

- Any FastAPI route registered inside a `lifespan` context manager will not be reachable in tests using `httpx.ASGITransport`. Register routes that have no genuine startup dependency eagerly in `create_app()`.
- Reserve `lifespan` for resources that genuinely need async setup/teardown: connection pools, cache clients, background schedulers.
- When lifespan placement is unavoidable, use one of these alternatives in tests:

```python
# Option A — starlette.testclient.TestClient (sync, handles lifespan):
from starlette.testclient import TestClient
with TestClient(app) as client:
    response = client.get("/metrics")
    assert response.status_code == 200

# Option B — asgi-lifespan package (async):
from asgi_lifespan import LifespanManager
async with LifespanManager(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/metrics")
```

## Related Issues

- Phase 1 plan: `docs/plans/2026-03-30-001-feat-dicom-saas-phase1-infrastructure-foundation-plan.md` (Unit 3 test notes mention the lifespan/TestClient pattern)
- Applies to every service added in Phase 2+ — auth, anon-engine, secure-ledger, audit-log all need the same `conftest.py` pattern
