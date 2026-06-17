# DEVLOG — RadiantShield

> Chain of thought, reasoning, and trade-offs for project-wide and
> cross-cutting changes. Per-module logs are linked in the index below.

## Project Overview

DICOM anonymisation platform that receives medical imaging studies via DICOM C-STORE,
anonymises PHI, stores files in MinIO, and supports restore/re-identification.
Built as a Docker Compose microservices stack. Services are Python (FastAPI / plain workers)
plus a Next.js 15 dashboard. See `CLAUDE.md` for the full reference guide.

### Architecture at a Glance

```
PACS → [dicom_scp] → anon_jobs queue → [anon_engine]
                                              ↓ routing rules match
                                        forward_jobs queue → [forward_engine]
                                              ↓ (if assurance_enabled)
                                        verify PHI → forward or block
                                              ↓ (if AI destination)
                                        [result_engine] ← AI vendor response
```

## Module Index

| Module | Log | Last Updated |
|--------|-----|-------------|
| *(no per-module DEVLOGs yet — root captures everything)* | | |

---
<!-- Entries below, newest first -->

## 2026-06-17 | mac/Windows edge binaries via S3 + EC2 instance role (no secret)

**Scope:** Cross-cutting — `deploy/start.sh`, `.github/workflows/cli-release.yml`, `.env.example`
**Files:** as above + `docs/adr/0002-…` (amendment)
**Commit/PR:** branch `feat/ecr-prebuilt-gateway` → PR #16 (reworked from ECR to S3)

### Why

The deployed gateway only served the Linux edge binary; mac/Windows 503'd. The
token-in-`.env` fetch (#14) was rejected — the box lacks `gh`, and the team won't
keep a long-lived token in the prod `.env`. ECR was prototyped but is net-new infra
Nitish hasn't set up. Committing the ~490MB binaries to git was rejected (repo bloat).

### What Was Considered

- **S3 + instance role (chosen):** CI uploads mac/Win to a private bucket via the
  existing GitHub OIDC role; the deploy `aws s3 sync`s them via the EC2 instance
  role. **No secret** (both ends IAM), minimal change (gateway still builds on-box),
  lighter setup than ECR (a bucket + a policy vs. a registry + login).
- **ECR image:** also secret-free and removes the on-box build, but more infra to
  stand up; deferred as a later optimisation.
- **GitHub token / Git LFS / raw commit:** rejected (secret in .env / box tooling /
  repo bloat respectively).

### Trade-offs Accepted

- Still a one-time AWS ask (bucket + 2 IAM policies + repo Variables + the bucket
  name in `.env`). Inert until configured — `CLI_BINARIES_S3_BUCKET` unset → Linux
  only (graceful 503), so merging early doesn't break the deploy.
- Gateway still builds on the EC2 box (~5 min) — S3 only solves the binary handoff,
  not the on-box build (that's what the deferred ECR option would also fix).

### Follow-ups / Known Issues

- **Blocked on AWS:** private S3 bucket; `s3:PutObject` on the OIDC role; `s3:GetObject`
  + `s3:ListBucket` on the instance role; region. Then set repo Variables
  (`CLI_BINARIES_S3_BUCKET` / `CLI_BINARIES_S3_ROLE` / `AWS_REGION`) + `CLI_BINARIES_S3_BUCKET`
  in the EC2 `.env`. No code change needed — pure runtime config.

## 2026-06-17 | Merge CLI-dev → production: deploy-time migrations + edge-binary baking

**Scope:** Cross-cutting — `infra/postgres/ledger/migrations`, `deploy/`, `services/gateway/Dockerfile`, `.github/workflows/cli-release.yml`
**Files:** `deploy/migrate.sh` (new), `deploy/start.sh`, `services/gateway/Dockerfile`, `.github/workflows/cli-release.yml`, migrations `008`–`012` (renumbered), `docs/adr/0002-deploy-time-migrations-and-binary-baking.md`
**Commit/PR:** branch `manas/CLI-dev` → PR into `production`

### Why

`production` is now live on AWS (CodePipeline → CodeDeploy → EC2 `docker compose up
--build`; dashboard on Amplify). Merging the large `manas/CLI-dev` branch in was
conflict-free at the git level (disjoint file sets — verified by dry-run merge) but
two things would have silently broken the deployed box: (1) five new ledger
migrations don't auto-apply on an existing volume (CLAUDE.md gotcha #8), and a
new `users` table is now required by auth; plus two branches both numbered
migrations `008`/`009`, an ordering collision. (2) The edge binaries are
git-ignored, so the CodeDeploy git revision carries none and the gateway bakes an
empty `cli-dist/` — the dashboard can't serve a downloadable `rshield`.

### What Was Considered

- **Migrations:** manual psql (forgettable, and now load-bearing) vs. naive
  run-all-`*.sql` (re-runs destructive statements, wrong order under the collision)
  vs. **a tracked/ordered/idempotent runner with `001`–`007` backfilled as applied**
  (chosen). Renumbered to a linear `008`–`012` as the root-cause fix.
- **Binary baking:** Git LFS for all four (~600MB pulled per deploy — rejected) vs.
  Linux-only in the Dockerfile (incomplete) vs. mac/Win via **S3** (rejected — a
  whole AWS resource to host public binaries CI already builds) vs. **GitHub
  Releases** (chosen): build `rshield-linux` in a gateway-Dockerfile stage at build
  time (always in-sync), CI publishes mac/Windows to a rolling `cli-latest`
  pre-release, `start.sh` fetches them with `gh release download`. No AWS. ADR 0002.
- **Auto-rebuild CLIs:** added a `paths`-filtered `push` trigger to `cli-release.yml`
  (scoped to `packages/cli|anonymiser|shared`, Makefile, specs) so the slow
  multi-OS build only fires when CLI-relevant code on production/CLI-dev changes.

### Trade-offs Accepted

- Every gateway image build now runs PyInstaller + the OCR stack (~3–5 min),
  mitigated by Docker layer caching keyed on the CLI/anonymiser/lock inputs only,
  and by raising the CodeDeploy `ApplicationStart` timeout 600s → 1800s.
- mac/Windows baking needs the EC2 `.env` to carry a `GITHUB_TOKEN` (read access to
  the private repo's releases). Until set, the `start.sh` fetch skips cleanly and the
  dashboard serves the Linux binary only (mac/Win → graceful 503).
- The migration runner targets the `db-ledger` container via `docker compose exec`;
  it assumes the compose service name stays `db-ledger`.
- `start.sh` reads single values from `.env` with `grep` — deliberately NOT `source`,
  which would mangle the doubled-dollar (`$$argon2id$$…`) auth hashes via `set -a`.

### Follow-ups / Known Issues

- **Manual once:** set `GITHUB_TOKEN` (releases:read) plus SMTP_* / DASHBOARD_BASE_URL
  / NEXT_PUBLIC_API_URL in the EC2 `.env` (see the PR's deploy checklist).
- The gateway CI `bake-gateway-image` job still builds an image it doesn't push to a
  registry; the EC2 deploy rebuilds locally. Unifying these is a later infra call.

## 2026-06-17 | Burnt-in pixel PHI redaction: PaddleOCR → RapidOCR, bundled into the edge binary

**Scope:** Cross-cutting — `packages/anonymiser` (engine), `Makefile` + `.github/workflows/cli-release.yml` (binary build), `services/gateway` (install scripts)
**Files:** `packages/anonymiser/radiantshield_anonymiser/pixel_redact.py`, `packages/anonymiser/pyproject.toml`, `packages/anonymiser/tests/test_pixel_redact.py`, `Makefile`, `.github/workflows/cli-release.yml`, `services/gateway/app/routers/cli_package.py`
**Commit/PR:** uncommitted (branch `manas/cli-windows-bake-(req,-pls-DO-NOT-DELETE)`)

### Why

The edge CLI redacts PHI burned into image **pixels** (ultrasound banners, scanned forms, secondary-capture screenshots) — text metadata anonymisation can't touch because it lives in `PixelData`, not a DICOM tag. The pipeline (OCR → match → black-out with OpenCV) initially used **PaddleOCR**, but a live agent run proved PaddleOCR **cannot run inside the PyInstaller `rshield` binary** (`The pipeline (OCR) does not exist!` — paddle's paddlex config/model data files aren't bundleable, and it downloads model weights at runtime to `~/.paddlex`). That meant the downloadable binary did metadata-only redaction, and burnt-in PHI was only stripped if the hospital separately `pip install`ed a heavy ~70-package ML extra — a non-starter for firewalled, often offline, hospital edge boxes. Goal: make burnt-in pixel redaction work **out of the box, fully offline, inside the single downloadable binary**, while keeping PHI on the edge.

### What Was Considered

- **Option A (chosen): RapidOCR (`rapidocr-onnxruntime`), bundled into the binary** — ONNX-based; the det/rec/cls models (~15MB) ship *inside* the wheel, onnxruntime is PyInstaller-friendly, runs on CPU, Apache-2.0. Verified (Step-0 spike) it runs with networking hard-disabled. `--collect-all` pulls the `.onnx` models into the frozen binary. Chosen because it's the only path that keeps the "one self-contained file, runs offline" promise *and* delivers real OCR.
- **Option B: Keep PaddleOCR, force it into PyInstaller** — rejected: paddle downloads models at runtime, ships giant C++ native libs that mis-collect, and would push the binary to ~2–3GB and break per-OS/per-release.
- **Option C: Docker image carrying OCR** — rejected as the default: many hospital edge boxes don't permit Docker; loses the simple binary-download UX. Kept as a mental fallback only.
- **Option D: localhost sidecar OCR service** — rejected: introduces a second process + the "is localhost a leak?" confusion (it isn't, but in-process is cleaner). In-process RapidOCR sidesteps it entirely.
- **Option E: cloud/platform-side OCR** — hard-rejected: the pixels ARE PHI, so OCR off the edge violates the core "PHI never leaves the box" invariant.
- **PII judge:** kept the dual matcher — **ledger-PHI fuzzy match** (catches this study's known PatientName/ID/dates, even OCR-mangled) **plus Presidio** (generic third-party PII: referring physician, phones). Presidio + spaCy `en_core_web_sm` (12MB, NOT the 382MB `lg`) bundled too; both MIT, offline. Chose `sm` over `lg` because the 370MB size delta isn't worth marginally better NER in a downloadable binary.

### Trade-offs Accepted

- **Download size ~188MB** (binary, barely compressible — ONNX models + onnxruntime native lib are already compressed). Acceptable; notably it's actually *smaller* than the prior metadata-only binary (~213MB) because RapidOCR's ONNX stack is far leaner than what was there. config/profiles/token add <10KB.
- **First-OCR latency ~40s** on the first study (onnxruntime + model load), then fast. Visible as `Using device of type: cpu`. Fine for a resident agent; would be jarring for a one-shot CLI call.
- **Lean-core discipline is now load-bearing.** The heavy OCR deps must stay *lazily imported inside functions* in `pixel_redact.py` so importing `radiantshield_anonymiser` (which the gateway/anon_engine depend on) never pulls them. A subprocess test (`test_importing_package_does_not_pull_heavy_ocr_deps`) guards this — an in-process check gave a false pass because a prior test had already imported OCR.
- **Selective redaction can still miss.** We redact regions matching ledger-PHI OR Presidio PII and *preserve* other text (per product choice to keep clinically-useful burnt-in text). A blanket "redact all detected text" would be strictly safer but over-redacts; the `_ocr_disabled_reason` latch + fail-safe (any OCR hiccup → ship metadata-only, never drop the study) bound the risk.
- **`strings` is a false-negative test for bundling** — collected data files (the `.onnx` models) aren't plaintext strings in the binary; had to verify via the PyInstaller archive TOC instead (714 OCR entries incl. the model `.onnx` files).

### Follow-ups / Known Issues

- **Only the mac binary is rebuilt + verified** (in-binary, offline: agent logged "blacked out 2 burnt-in region(s)"). Linux (`make cli-dist-linux`) and the Windows CI binary still need building + re-baking into the gateway image so the dashboard's per-OS downloads all carry OCR.
- **PyInstaller + spaCy/onnxruntime data-file fragility** — `--collect-all` handled it here, but spaCy's model registry or an onnxruntime data file can need a `--collect-data` hook on a future version bump; watch the first-run OCR for missing-file errors (the latch keeps any failure a clean skip).
- **First-run latency** could be hidden behind a warm-up at agent start (load the OCR engine once on boot, not on first study).
- The pixel-redaction audit count (`pixel_pass_ran` / `pixel_regions_redacted`) flows edge → gateway → study-detail badge (migration 009) and is engine-agnostic — unaffected by this swap.



**Scope:** Cross-cutting — `services/anon_engine`, `services/forward_engine`, `services/gateway`, `services/dashboard`
**Files:** `anon_engine/main.py`, `forward_engine/main.py`, `gateway/app/routers/studies.py`, `services/dashboard/src/components/ProfileEditor.tsx`
**Commit/PR:** `43874c0` (PR #8 — `feat/enterprise-ai-routing`)

### Why

The platform previously supported a single anonymisation profile per organisation with no way to route different study types (modality, body part, originating PACS) to different AI vendors or destinations. Enterprise customers need studies to be dispatched to different downstream vendors based on routing rules — e.g., CT studies to Vendor A, MRI to Vendor B — with per-rule PHI assurance gating so each vendor only ever receives clean DICOM. Without this, the forward engine would blindly push every study to the same destination regardless of modality, and there was no way to enforce vendor-specific anonymisation profiles at dispatch time.

### What Was Considered

- **Option A (chosen): Rule engine in `anon_engine` evaluates conditions at job-pick-up time** — the routing decision happens at the point where modality is already known (extracted from the DICOM SOP), keeping routing logic co-located with anonymisation. The matched `destination_id` and `profile_id` are written into the DB row and carried forward in the queue job payload. Chosen because anon_engine already has the fully parsed DICOM object, making condition evaluation cheap and accurate.

- **Option B: Separate routing-decision service** — a dedicated microservice that receives a study metadata envelope and responds with `{destination_id, profile_id}`. Not chosen because it adds a synchronous inter-service call on the hot anonymisation path, increases failure surface, and the routing logic is simple enough to inline.

- **Option C: Routing at the gateway (pre-anonymisation)** — decide destination when the study is first received. Rejected because modality isn't reliably available from C-STORE association metadata alone; it requires opening the SOP file, which is the anon_engine's job.

- **Verify mode** — a special path where `assurance_enabled=True` rules skip anonymisation and instead verify that the incoming DICOM is already clean (useful for vendors that send pre-anonymised studies). The forward_engine handles verify-mode jobs by reading from the `originals` bucket rather than `anonymised`. This was introduced to avoid re-anonymising studies that vendors guarantee are already clean, but it creates a trust boundary: the platform is relying on the vendor's assertion. Decided to keep it with a clear `verify_mode=True` flag in the job and audit events so the trust assumption is logged.

### Trade-offs Accepted

- **verify_mode is trust-based.** When `assurance_enabled=True` on a routing rule, the platform verifies PHI via `assess_phi_tags()` on the originals, then forwards them as-is if clean. If the scanner embeds PHI in private tags that `assess_phi_tags()` doesn't model, it will pass the gate. The alternative — always re-anonymise — would break vendor workflows that depend on specific anonymised-tag layouts. Accepted the risk; it's mitigated by the assurance scan and the audit trail.

- **Multi-select Modality conditions use OR logic (any match wins).** A rule with `modality IN [CT, MRI]` matches any study where the extracted modality is CT or MRI. This was the simplest semantics to implement and explain to operators, but it means there's no AND logic across conditions (e.g., "CT AND from PACS-A"). If AND-logic is needed it will require a condition schema change.

- **Routing rules evaluated top-down, first match wins.** No priority field — rule ordering in the DB determines precedence. This is simple but means UI ordering matters. Operators can reorder rules via the dashboard; there is no override or priority weight system.

- **`study_uid` is carried in verify-mode job payloads** — this is PHI-adjacent (the study UID can be used to re-identify if combined with external data). It is not logged in query strings or returned to clients, but it lives in the Valkey queue payload. This was necessary to locate the originals bucket prefix. Accepted with the constraint that Valkey is on the `backend` internal Docker network.

### Follow-ups / Known Issues

- Routing rule conditions only support `Modality` today. Body part, originating PACS AE title, and study description were discussed but deferred. The condition schema in the DB has a `conditions` JSONB column, so adding new condition types is backward-compatible.
- No AND-logic across conditions — see trade-offs above.
- The `result_engine` service directory exists in the repo but is not yet wired into the Docker Compose stack or documented in `CLAUDE.md`. It appears to be the planned consumer of AI vendor responses (SR DICOM results). Status: stub / in-progress.
- Dashboard routing rule editor is functional but lacks drag-to-reorder for rule priority management. Currently operators delete and re-create rules to change order.

---

## 2026-06-03 | Initial devlog baseline — project cloned to production workspace

**Scope:** Root
**Files:** This file
**Commit/PR:** `43874c0` (HEAD on production branch at time of clone)

### Why

No DEVLOG existed in the repository. Creating this baseline to capture the decision history going forward, starting from the current production HEAD. The project has ~40 commits of prior history including the full anonymisation pipeline, PHI assurance gate, multi-protocol forward engine, PACS simulator, and the enterprise AI routing feature merged in PR #8.

### What Was Considered

N/A — this is an administrative entry to establish the log.

### Trade-offs Accepted

Prior decisions (Units 1–10 in the commit history, assurance gate, routing, PACS sim) are not back-filled here. The `CLAUDE.md` and `docs/` directory contain the architectural reference; the git log contains the commit-level history. Logging will be forward-looking from this point.

### Follow-ups / Known Issues

- Consider per-module DEVLOG files for `anon_engine`, `forward_engine`, and `result_engine` as those are the highest-velocity services.
