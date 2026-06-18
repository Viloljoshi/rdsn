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
3. Build Linux in the Dockerfile + ship mac/Windows via **S3** — rejected: adds a
   standalone AWS resource (bucket + IAM write role) for hosting public binaries
   that CI already produces. Not worth a new cloud dependency.
4. **Build Linux in the Dockerfile + mac/Windows via GitHub Releases (chosen):**
   build `rshield-linux` in a dedicated gateway-Dockerfile stage at image-build
   time (always present, always in-sync with deployed source); CI builds the
   mac/Windows binaries on native runners and publishes them to a rolling
   `cli-latest` GitHub pre-release; `start.sh` fetches them with `gh release
   download` into `cli-dist/` before the image build. No AWS, reuses GitHub.

## Decision

Adopt option 4 for binaries (and the tracked runner for migrations). Concretely:

- `infra/postgres/ledger/migrations/` renumbered to a linear `008`–`012`.
- `deploy/migrate.sh` — tracked runner (psql inside the `db-ledger` container; no
  host psql or creds needed). Wired into `deploy/start.sh` after a health gate.
- `services/gateway/Dockerfile` gains a `cli-builder` stage mirroring
  `make cli-dist-linux` (RapidOCR + Presidio + OpenCV + spaCy bundled, offline).
- `.github/workflows/cli-release.yml` auto-rebuilds on CLI-relevant path changes
  and publishes mac/Windows binaries to a rolling `cli-latest` GitHub pre-release;
  `start.sh` fetches them with `gh release download` (gated on `GITHUB_TOKEN` in
  `.env`, since the repo is private), degrading to Linux-only cleanly if unset.
- `appspec.yml` `ApplicationStart` timeout raised 600s → 1800s to accommodate the
  build-on-deploy of the gateway image on a cold Docker cache.

## Consequences

**Good**
- A deploy ends with the schema migrated and a fresh, in-sync Linux edge binary —
  no manual steps on the happy path.
- Migration order is unambiguous forever; destructive statements fire exactly once.
- No large blobs in git; the Linux binary is never stale relative to the source.
- No new cloud resource — mac/Windows binaries ride on GitHub Releases that CI
  already produces.

**Bad / costs**
- Every gateway image build runs PyInstaller + the OCR stack (~3–5 min added),
  mitigated by Docker layer caching keyed on CLI/anonymiser/lock inputs, and by the
  1800s ApplicationStart budget.
- mac/Windows baking needs the EC2 `.env` to carry a `GITHUB_TOKEN` with `read`
  access to the private repo's releases. Until set, the dashboard serves the Linux
  binary only; mac/Windows return a graceful 503 from `/cli/install`.
- `start.sh` now sources `.env` to read the bucket name — values stay on the box.

## Amendment (2026-06-17) — mac/Windows binaries via S3 + the EC2 instance role

The `GITHUB_TOKEN`-in-`.env` approach above shipped but was rejected in practice: a
live deploy showed the EC2 box lacks the `gh` CLI, and the team judged a long-lived
token in the prod `.env` to be poor practice. An ECR-image variant was prototyped
but ECR was net-new infra. The accepted fix keeps the change minimal **and** stores
no secret:

- **CI uploads the mac/Windows binaries to a private S3 bucket** (`s3://<bucket>/cli-bin/`)
  using an **IAM user's access keys**, stored as GitHub **Secrets** (encrypted, off
  the server). (An OIDC role would avoid even this; the IAM user was the chosen
  setup — the key lives only in GitHub Secrets, never in the server `.env`.)
- **The EC2 deploy `aws s3 sync`s them** into `cli-dist/` before the gateway build,
  authenticated by the **EC2 instance role** — no token, no credentials in `.env`.
  `start.sh` reads only the bucket *name* from `.env` (a name, not a secret).
- The Linux binary is still built in the gateway Dockerfile; the gateway still
  builds on the box (no ECR). `CLI_BINARIES_S3_BUCKET` unset → Linux-only (graceful
  503 for mac/Windows), so nothing breaks pre-configuration.
- CI also still publishes the binaries to the `cli-latest` GitHub pre-release as a
  human-facing download; the deploy does not depend on it.

This supersedes the `GITHUB_TOKEN` step. One-time setup (AWS): a private S3 bucket
(`radiant-cli-store`); `s3:PutObject` on the IAM user used by CI; `s3:GetObject` +
`s3:ListBucket` on the EC2 instance role. Repo **Secrets** `AWS_ACCESS_KEY_ID` /
`AWS_SECRET_ACCESS_KEY` (the IAM user's key); repo **Variables**
`CLI_BINARIES_S3_BUCKET` / `AWS_REGION`; and `CLI_BINARIES_S3_BUCKET` in the EC2
`.env`. The only stored credential is the CI key in GitHub Secrets — the server
stays secret-free (instance role).
