# 2. Deploy-time DB migrations and edge-binary baking on the production EC2 stack

- Status: accepted
- Date: 2026-06-17
- Deciders: RadiantShield team

## Context and Problem Statement

The `production` branch is now deployed to AWS: the backend runs on an EC2 box via
**CodePipeline → CodeDeploy** (`appspec.yml` + `deploy/*.sh` → `docker compose up
--build`), and the dashboard builds separately on **Amplify**. We need to merge a
large feature branch (`manas/CLI-dev`) into `production`. Two production concerns
surfaced that a plain git merge does not solve:

1. **Schema migrations don't auto-apply.** The ledger DB schema is created once
   from `infra/postgres/ledger/init/01_schema.sql` on first volume creation; after
   that, files in `infra/postgres/ledger/migrations/` must be applied **manually**
   (CLAUDE.md gotcha #8 — "No Alembic"). The merge brings five new migrations,
   including a new `users` table and invite columns the auth service now requires.
   On the already-deployed box (existing volume) those would never run, so user
   management / invites would fail at runtime. Worse, two feature branches each
   numbered their migrations `008`/`009` independently — a real ordering collision.

2. **The edge binaries aren't in git, so the deploy bakes none.** The gateway image
   `COPY`s `services/gateway/cli-dist/` to serve downloadable `rshield` binaries,
   but `rshield-*` is intentionally git-ignored (build artifacts, ~150–200MB each).
   CodeDeploy ships the git revision, so on EC2 `cli-dist/` is empty → the
   dashboard's Edge Package builder can't offer a binary. PyInstaller **cannot
   cross-compile**, so the Linux box can build only the Linux binary itself.

## Decision Drivers

- **Zero manual post-deploy steps** for the common path — a deploy should leave the
  system fully working without someone remembering to SSH in and run SQL.
- **Never re-run or reorder destructive migrations** (some `DELETE`/`DROP
  CONSTRAINT`/`UPDATE`); apply each exactly once, in an unambiguous order.
- **Don't bloat the repo / pipeline artifact** with hundreds of MB of binaries.
- **Full OS coverage** for the downloadable edge binary (Linux + macOS + Windows).
- Keep everything **idempotent** — `docker compose up --build` runs on every deploy.

## Considered Options

**Migrations**
1. Document a manual `psql` step in the PR — rejected as the default: forgettable,
   and the new tables make it load-bearing, not optional.
2. Naively run every `*.sql` on each deploy — rejected: re-runs destructive
   statements, and the `008`/`009` collision makes filename-order wrong.
3. **A tracked, ordered, idempotent runner** (chosen) — renumber migrations into a
   unique linear sequence (`008`–`012`), record applied ones in a
   `schema_migrations` table, apply only pending files (each in its own
   transaction), and **backfill `001`–`007` as applied** on an already-deployed DB
   so historical migrations are never re-run. Run from `start.sh` after db-ledger
   is healthy.

**Binary baking**
1. Commit binaries via Git LFS — rejected: ~600MB of LFS, pulled every deploy.
2. Linux-only, built in the Dockerfile — rejected as incomplete (no mac/Windows).
3. **Hybrid (chosen):** build `rshield-linux` in a dedicated gateway-Dockerfile
   stage at image-build time (always present, always in-sync with deployed source),
   while CI builds the mac/Windows binaries on native runners, uploads them to S3,
   and `start.sh` syncs them into `cli-dist/` before the image build.

## Decision

Adopt option 3 for both. Concretely:

- `infra/postgres/ledger/migrations/` renumbered to a linear `008`–`012`.
- `deploy/migrate.sh` — tracked runner (psql inside the `db-ledger` container; no
  host psql or creds needed). Wired into `deploy/start.sh` after a health gate.
- `services/gateway/Dockerfile` gains a `cli-builder` stage mirroring
  `make cli-dist-linux` (RapidOCR + Presidio + OpenCV + spaCy bundled, offline).
- `.github/workflows/cli-release.yml` auto-rebuilds on CLI-relevant path changes
  and uploads mac/Windows binaries to S3; `start.sh` syncs them in (both gated on
  `CLI_BINARIES_S3_BUCKET` so an unconfigured repo degrades to Linux-only cleanly).

## Consequences

**Good**
- A deploy ends with the schema migrated and a fresh, in-sync Linux edge binary —
  no manual steps on the happy path.
- Migration order is unambiguous forever; destructive statements fire exactly once.
- No large blobs in git; the Linux binary is never stale relative to the source.

**Bad / costs**
- Every gateway image build runs PyInstaller + the OCR stack (~3–5 min added),
  mitigated by Docker layer caching keyed on CLI/anonymiser/lock inputs.
- mac/Windows baking needs one-time AWS setup (S3 bucket + an OIDC write role +
  the `CLI_BINARIES_S3_BUCKET` / `CLI_BINARIES_S3_ROLE` / `AWS_REGION` repo vars).
  Until then the dashboard serves the Linux binary only; mac/Windows return a
  graceful 503 from `/cli/install`.
- `start.sh` now sources `.env` to read the bucket name — values stay on the box.
