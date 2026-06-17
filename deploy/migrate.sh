#!/bin/bash
#
# Tracked, ordered ledger-DB migration runner.
#
# The init script (infra/postgres/ledger/init/01_schema.sql) only runs ONCE, on
# first volume creation. On an already-deployed box the volume already exists, so
# new migrations in infra/postgres/ledger/migrations/ are NOT applied automatically.
# This script closes that gap on every deploy:
#
#   * records applied migrations in a schema_migrations table,
#   * applies each pending .sql exactly once, in filename order,
#   * each in its own transaction (a failure rolls back that file, stops the run),
#   * is safe to run on every deploy — already-applied files are skipped.
#
# It runs psql INSIDE the db-ledger container, so the host needs no psql client
# and no DB credentials (POSTGRES_USER / POSTGRES_DB already live in the container).
#
# Invoked by deploy/start.sh after db-ledger reports healthy. Can also be run by
# hand:  ./deploy/migrate.sh
#
set -euo pipefail

DEPLOY_DIR="${DEPLOY_DIR:-/home/ubuntu/radiant-shield}"
cd "$DEPLOY_DIR"

MIGRATIONS_DIR="infra/postgres/ledger/migrations"
SERVICE="db-ledger"

# Resolve the compose command (v2 plugin vs legacy binary).
if docker compose version >/dev/null 2>&1; then
  DC="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
  DC="docker-compose"
else
  echo "migrate: docker compose not found" >&2
  exit 1
fi

# Run a psql command inside the db-ledger container. POSTGRES_USER / POSTGRES_DB
# are set by the postgres image from the compose environment.
psql_exec() {
  $DC exec -T "$SERVICE" \
    psql -v ON_ERROR_STOP=1 --no-psqlrc -q \
    -U "$POSTGRES_USER_IN_CONTAINER" -d "$POSTGRES_DB_IN_CONTAINER" "$@"
}

# Read the user/db the postgres container actually uses (don't assume host env).
POSTGRES_USER_IN_CONTAINER="$($DC exec -T "$SERVICE" printenv POSTGRES_USER | tr -d '\r')"
POSTGRES_DB_IN_CONTAINER="$($DC exec -T "$SERVICE" printenv POSTGRES_DB | tr -d '\r')"

if [ -z "$POSTGRES_USER_IN_CONTAINER" ] || [ -z "$POSTGRES_DB_IN_CONTAINER" ]; then
  echo "migrate: could not read POSTGRES_USER/POSTGRES_DB from $SERVICE" >&2
  exit 1
fi

echo "migrate: target ${POSTGRES_DB_IN_CONTAINER} as ${POSTGRES_USER_IN_CONTAINER}"

# Ledger of applied migrations. id = the migration filename.
fresh_ledger="$(psql_exec -tAc \
  "SELECT to_regclass('public.schema_migrations') IS NULL;" | tr -d '[:space:]')"

psql_exec -c "CREATE TABLE IF NOT EXISTS schema_migrations (
                id          TEXT PRIMARY KEY,
                applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
              );" >/dev/null

# Backfill on an ALREADY-DEPLOYED database. If schema_migrations did not exist
# yet but the schema does (the 'studies' table is present), this DB predates the
# tracking table — its existing migrations (001–007, applied via init/manual
# steps before this runner existed) must be marked applied so we don't re-run
# them. We mark every migration EXCEPT the genuinely-new 008+ as already applied.
# A truly fresh volume (no studies table) skips this — init created the full
# schema and the runner will record everything from scratch.
if [ "$fresh_ledger" = "t" ]; then
  schema_exists="$(psql_exec -tAc \
    "SELECT to_regclass('public.studies') IS NOT NULL;" | tr -d '[:space:]')"
  if [ "$schema_exists" = "t" ]; then
    echo "migrate: existing DB detected — backfilling pre-008 migrations as applied"
    for path in $(ls -1 "$MIGRATIONS_DIR"/*.sql | sort); do
      name="$(basename "$path")"
      case "$name" in
        00[1-7]_*) psql_exec -c \
          "INSERT INTO schema_migrations (id) VALUES ('${name}')
             ON CONFLICT (id) DO NOTHING;" >/dev/null ;;
      esac
    done
  fi
fi

applied_count=0
skipped_count=0

# Apply in lexical filename order (001_, 002_, … 012_). The files are numbered
# linearly with no duplicates, so sort order == intended apply order.
for path in $(ls -1 "$MIGRATIONS_DIR"/*.sql | sort); do
  name="$(basename "$path")"

  already="$(psql_exec -tAc \
    "SELECT 1 FROM schema_migrations WHERE id = '${name}';" | tr -d '[:space:]')"
  if [ "$already" = "1" ]; then
    skipped_count=$((skipped_count + 1))
    continue
  fi

  echo "migrate: applying ${name}"
  # Wrap the file + the bookkeeping insert in ONE transaction: if the migration
  # fails, ON_ERROR_STOP aborts and nothing (including the ledger row) commits.
  {
    echo "BEGIN;"
    cat "$path"
    echo ""
    echo "INSERT INTO schema_migrations (id) VALUES ('${name}');"
    echo "COMMIT;"
  } | $DC exec -T "$SERVICE" \
        psql -v ON_ERROR_STOP=1 --no-psqlrc -q \
        -U "$POSTGRES_USER_IN_CONTAINER" -d "$POSTGRES_DB_IN_CONTAINER"

  applied_count=$((applied_count + 1))
done

echo "migrate: done — ${applied_count} applied, ${skipped_count} already present"
