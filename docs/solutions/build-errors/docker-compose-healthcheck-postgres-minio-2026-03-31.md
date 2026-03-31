---
module: dicom-saas-platform
date: 2026-03-31
problem_type: build_error
component: development_workflow
symptoms:
  - "pg_isready healthcheck fails with 'too many command-line arguments (first is alias_ledger)'"
  - "LEDGER_DB_USER expands to empty string inside postgres container causing word-split on -d argument"
  - "MinIO healthcheck fails with '/bin/sh: wget: command not found'"
  - "Docker Compose services report (unhealthy) on first stack bring-up"
root_cause: config_error
resolution_type: config_change
severity: high
related_components:
  - database
  - tooling
tags:
  - docker-compose
  - healthcheck
  - postgres
  - pg-isready
  - minio
  - curl
  - wget
  - environment-variables
---

# Docker Compose Healthcheck Failures — PostgreSQL Env Var and MinIO Missing wget

Both problems appeared during the first `docker compose up` of Phase 1, preventing several services from ever reaching `(healthy)` status.

## Problem 1: PostgreSQL Healthcheck — Host Env Var Not in Container

The PostgreSQL healthcheck referenced a host `.env` variable that was not injected into the container's environment, causing `pg_isready` to receive malformed arguments and return exit code 3.

### Symptoms

```
pg_isready: error: too many command-line arguments (first is "alias_ledger")
```

Container status: `(unhealthy)`

### What Didn't Work

The docker-compose.yml healthcheck:
```yaml
healthcheck:
  test: ["CMD-SHELL", "pg_isready -U $$LEDGER_DB_USER -d alias_ledger"]
```

`LEDGER_DB_USER` is defined in the host `.env` file and consumed by Docker Compose as:
```yaml
environment:
  POSTGRES_USER: ${LEDGER_DB_USER}
  POSTGRES_PASSWORD: ${LEDGER_DB_PASSWORD}
  POSTGRES_DB: alias_ledger
```

This maps the host variable to `POSTGRES_USER` in the container — but `LEDGER_DB_USER` itself is **not** propagated. When the shell inside the container evaluated `$$LEDGER_DB_USER`, it resolved to an empty string. Word-splitting then dropped the empty argument:

```
# Intended:
pg_isready -U ledger_user -d alias_ledger

# Actual (after empty-string word split):
pg_isready -U -d alias_ledger
#               ^^ -U consumed -d as its argument
#                             ^^ alias_ledger became unrecognized positional arg
```

### Solution

Use `$$POSTGRES_USER` — the variable the postgres image actually sets in the container:

**Before:**
```yaml
test: ["CMD-SHELL", "pg_isready -U $$LEDGER_DB_USER -d alias_ledger"]
```

**After:**
```yaml
test: ["CMD-SHELL", "pg_isready -U $$POSTGRES_USER -d alias_ledger"]
# POSTGRES_USER is set by the postgres image; LEDGER_DB_USER is not in the container env.
```

### Why This Works

The postgres Docker image's entrypoint sets `POSTGRES_USER` as an environment variable inside the container from the `environment.POSTGRES_USER` compose value. `$$` in a YAML CMD-SHELL healthcheck is Docker Compose's escape sequence for a literal `$`, so the shell inside the container evaluates `$POSTGRES_USER` — which exists and holds the correct username.

### Prevention

- In Docker Compose healthchecks, only reference environment variables explicitly listed under the service's own `environment:` block.
- Never use `$$HOST_VAR` in a healthcheck unless `HOST_VAR` is also forwarded to the container via `environment:`.
- To verify what's available inside a running container: `docker exec <container> env | grep POSTGRES`
- Quick diagnostic for malformed pg_isready arguments: `docker inspect <container> --format '{{json .State.Health.Log}}'` — the `Output` field shows the exact error text.

---

## Problem 2: MinIO Healthcheck — wget Not Available in Official Server Image

The MinIO container's healthcheck used `wget`, which is not present in the MinIO server image, causing the container to stay permanently `(unhealthy)`.

### Symptoms

```
/bin/sh: wget: command not found
```

Container status: `(unhealthy)`

### What Didn't Work

Healthcheck from the plan (based on an outdated note referencing minio/minio#18389):
```yaml
test: ["CMD-SHELL", "wget -qO- http://localhost:9000/minio/health/live || exit 1"]
```

The note said "curl was removed from the MinIO image, use wget instead." That note was wrong for this release — `wget` is also absent. The MinIO server image availability of HTTP utilities varies by release and cannot be assumed from docs or older notes.

### Solution

Verify first, then write the healthcheck:

```bash
# Verify what's available in the pinned release before writing the healthcheck:
docker run --rm --entrypoint /bin/sh quay.io/minio/minio:RELEASE.2025-04-22T22-12-26Z \
  -c "which curl wget"
# Output: /usr/bin/curl
```

**Before:**
```yaml
test: ["CMD-SHELL", "wget -qO- http://localhost:9000/minio/health/live || exit 1"]
```

**After:**
```yaml
test: ["CMD-SHELL", "curl -f http://localhost:9000/minio/health/live || exit 1"]
# curl is available in RELEASE.2025-04-22T22-12-26Z.
# The /minio/health/live endpoint returns 200 with no auth required.
```

### Why This Works

`RELEASE.2025-04-22T22-12-26Z` ships `/usr/bin/curl`. The MinIO liveness endpoint `/minio/health/live` returns HTTP 200 with no authentication, making it suitable for a `curl -f` check. The `-f` flag causes curl to exit non-zero on HTTP error responses — the correct failure signal for a Docker healthcheck.

### Prevention

- When pinning a MinIO image version, always run `which curl wget` inside that specific release before writing healthchecks. Availability has changed across releases and no stable assumption holds.
- The `mc ready` command (used in older patterns) requires the `mc` binary — which is NOT in the MinIO server image. Use the HTTP health endpoint instead.
- Verification one-liner to run before updating the docker-compose.yml:

```bash
docker run --rm --entrypoint /bin/sh quay.io/minio/minio:<NEW_TAG> -c "which curl wget mc"
```

- The MinIO health endpoints that do not require auth:
  - `/minio/health/live` — liveness (process up)
  - `/minio/health/ready` — readiness (ready to serve)
  - `/minio/health/cluster` — cluster health (distributed mode only)

## Related Issues

- Phase 1 plan: `docs/plans/2026-03-30-001-feat-dicom-saas-phase1-infrastructure-foundation-plan.md` (Unit 4 Docker Compose approach section)
- The `db-audit` service uses the same `$$POSTGRES_USER` fix — apply this pattern to every postgres healthcheck in the stack
- When MinIO is upgraded to a new release tag in future phases, re-run the `which curl wget` check before assuming the healthcheck still works
