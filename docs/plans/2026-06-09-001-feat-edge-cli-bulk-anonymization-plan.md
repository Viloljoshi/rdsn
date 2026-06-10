---
title: "feat: Edge CLI + Edge Proxy Node for Bulk Anonymization"
type: feat
status: completed
date: 2026-06-09
deepened: 2026-06-09
origin: docs/brainstorms/2026-06-09-edge-cli-bulk-anonymization-requirements.md
---

# feat: Edge CLI + Edge Proxy Node for Bulk Anonymization

## Overview

Add a client-installable **edge node** (long-running daemon) plus a **CLI** that
bulk-ingests a folder of DICOM, anonymises and vaults PHI **locally inside the client's
secure network**, and forwards **only de-identified** studies to the central platform.
Central routes de-identified studies to AI vendors and holds the de-identified results;
the edge **polls** (outbound-only), re-identifies results with its **local** vault, and
delivers them to a local PACS. Central receives **no direct identifiers** — a de-identified,
Limited-Dataset-grade study (shifted dates, scrubbed free-text), never the real
`StudyInstanceUID` or the PHI vault. (Deepening note: the earlier "never receives PHI" framing
was tightened — see Risks for residual-identifier treatment.)

The good news from research: the hard parts (`anonymise`, `reidentify_dicom`,
`crypto.encrypt_phi/decrypt_phi`, `egress.send_cstore/send_dicomweb`) are already pure,
infra-free functions. The edge is largely a **re-skin of the existing worker
orchestration** against local storage, plus a small, clean central-side ingest/poll API.

## Problem Frame

Today the only bulk client is the 3002 PACS Simulator GUI, which C-STOREs **raw** DICOM
into central and relies on the **server-side** `anon_engine` to de-identify. That (a)
has no automation surface for large study sets and (b) sends raw PHI out of the secure
network — a non-starter for hospitals with strict data-residency posture. (see origin:
docs/brainstorms/2026-06-09-edge-cli-bulk-anonymization-requirements.md)

## Requirements Trace

Carried from the origin document:

- **R1.** One-command install provisions a running edge node + CLI on the client's server.
- **R2.** Enrollment with central via an install token; edge then pulls operating config.
- **R3.** Recursive folder bulk ingest with visible progress (v1 ingest mode).
- **R4.** Edge-side anonymisation (PS3.15 profiles); raw PHI never leaves the network.
- **R5.** Local PHI vault, encrypted under a per-edge key held only at the edge.
- **R6.** Forward only de-identified studies to central.
- **R7.** Outbound-only networking; edge polls central for AI results.
- **R8.** Edge-side re-identification using the local vault → deliver to local PACS.
- **R9.** CLI operational surface (install/enroll, start/stop, status, ingest, logs).
- **R10.** Bulk safety & idempotency (no double-processing; resumable; crash-safe).
- **R11.** Audit continuity (local log + de-identified status/audit to central).
- **R12.** Central accepts pre-anonymised edge studies **without re-anonymising**, tracks
  the alias without PHI, and makes results retrievable by the originating edge.

## Scope Boundaries

- **v1 ingest = recursive folder only.** C-STORE proxy listener, ZIP ingest, watch-folder
  are deferred (architect the node so a proxy listener can be added without rework). (see origin)
- **Central routes on surviving (non-PHI) tags only** (Modality, BodyPartExamined,
  StudyDescription-when-kept). Rules on ReferringPhysicianName / InstitutionName will not
  fire for edge studies — documented v1 limitation (user-confirmed). Edge-side routing is
  a future enhancement.
- **AI-vendor routing stays at central**; edge does not route to vendors directly, and
  there is no standalone/air-gapped mode (central enrolment required). (see origin)
- **3002 GUI unchanged**; the CLI/edge is a parallel surface.
- **Single edge per client for v1**; multi-edge fleet management out of scope.
- **No key escrow / central key recovery in v1.** (see origin Key Decisions)

## Context & Research

### Relevant Code and Patterns

- **Pure, reuse-verbatim functions** (no infra coupling):
  - `services/anon_engine/anon_engine/anonymise.py` — `anonymise(raw_bytes, alias_patient_id,
    alias_study_uid, profile_config=None, base_profile=None, date_offset_days=0) ->
    (bytes, phi_dict)` and `extract_phi(ds) -> dict`. Critical ordering invariant: `ds.walk`
    → `remove_private_tags()` → embed alias in `0x0009`/`DICOM_PLATFORM` block.
  - `services/result_engine/result_engine/reidentify.py` — `reidentify_dicom(result_bytes,
    phi_tags) -> bytes`.
  - `packages/shared/shared/crypto.py` — `encrypt_phi/decrypt_phi` (AES-256-GCM, 12-byte nonce).
  - `packages/shared/shared/egress.py` — `send_cstore(files, ae_title, host, port,
    calling_ae_title=None)`, `send_dicomweb(files, endpoint_url, credentials)`. Both take
    `list[bytes]` — exactly what folder ingest produces. (From the just-completed
    2026-06-08-001 STOW-RS plan; reuse verbatim, inherits the presentation-context fix.)
  - `packages/shared/shared/validation.py` — `assess_phi_tags(bytes, strict)` for the
    **mandatory, blocking** pre-forward PHI safety gate at the edge (Unit 7).
- **Orchestration blueprints** (do NOT import — they bind MinIO/psycopg2/redis; reimplement
  against local storage): `anon_engine/main.py` `_process_job` (per-study loop, manifest
  hash, status machine, orphan recovery `_recover_orphaned_jobs`, `_scan_stale_*`);
  `result_engine/main.py` + `result_ingest.py` (dual-loop + retry/backoff + `_cstore_result`).
- **Central ingest today**: `dicom_scp/handler.py` upserts a `studies` row at `receiving`
  → `received` → `rpush(ANON_JOBS)`. Schema: `infra/postgres/ledger/init/01_schema.sql`
  (`studies`, `alias_mappings`). Status enum + CHECK must stay in sync
  (`shared/study_status.py` + `01_schema.sql` CHECK).
- **Gateway/auth patterns**: app-factory + `lifespan` + `create_app` (`gateway/app/main.py`);
  JWT via `gateway/app/dependencies.py` (`get_current_user`, `require_admin`); token issuance
  in `services/auth/app/routers/auth.py` (`_issue_token`, shared `jwt_secret`); streaming
  downloads in `gateway/app/routers/studies.py`.
- **Vault analog**: `services/secure_ledger/app/routers/internal.py`
  (`store`/`lookup`, idempotent `ON CONFLICT`), `alias_mappings` 4-column table, per-org key
  via `secure_ledger/app/config.py` `get_org_key` (base64 → exactly 32 bytes, fail-fast).
- **Workspace/packaging**: root `pyproject.toml` `members=["packages/*","services/*"]`;
  per-member `pyproject.toml` + `[tool.uv.sources] shared = { workspace = true }`; two-stage
  uv Dockerfile template (`anon_engine/Dockerfile`).

### Institutional Learnings

- `docs/solutions/test-failures/uv-workspace-pytest-fastapi-asgi-lifespan-2026-03-31.md` —
  new workspace members need their own `conftest.py` doing `sys.path.insert(0, ...)`; never
  register test-reachable FastAPI routes inside `lifespan` (use `create_app`).
- `docs/solutions/integration-issues/redis-to-http-webhooks-refactor-2026-04-02.md` —
  single-consumer events should be **outbound HTTP, env-gated, fire-and-forget** (the exact
  edge→central status/audit + poll pattern). Adding `shared` to a new member needs BOTH the
  `dependencies` entry AND `[tool.uv.sources]` + `uv lock`, or `ModuleNotFoundError` at build.
- `docs/solutions/build-errors/docker-compose-healthcheck-postgres-minio-2026-03-31.md` —
  if a compose bundle is shipped, reference only container-local env vars and verify
  in-container tooling before writing healthchecks.
- **Source gotchas the edge must preserve**: `pydicom.config.convert_wrong_length_to_UN =
  True` in every process that calls `dcmread`; anonymisation ordering invariant; `decrypt_phi`
  raises `InvalidTag` on tamper/wrong-key — never swallow it; LREM/queue must use original
  raw bytes (if any Redis is used); psycopg2/SQLite connections are not thread-safe → new
  connection per use.

### External References

- None. The codebase has strong local patterns for every layer; the only greenfield bits
  (CLI framework, enrollment token) follow existing `auth`/Typer conventions. External
  research skipped intentionally.

## Key Technical Decisions

- **Promote pure logic to `shared`, don't cross-import services.** Move `anonymise.py` and
  `reidentify.py` into `packages/shared/shared/`, leaving re-export shims in the existing
  services (mirrors the egress.py promotion in 2026-06-08-001). The edge then depends only on
  `shared`, never on `anon_engine`/`result_engine` service packages.
- **Local vault = encrypted SQLite + `shared.crypto` with per-record key derivation.** [Deepened]
  Encrypt each PHI record under a **per-record key derived via HKDF(master_key, salt=alias_id)**
  (or use AES-256-GCM-SIV) — *not* one master key with random nonces. Reason: at bulk volume a
  single key with 12-byte random nonces approaches the GCM birthday bound, and a nonce reuse is
  catastrophic (plaintext-XOR leak + auth-tag forgery). Per-record derivation makes each key
  encrypt exactly once, so nonce-collision risk is effectively zero. The per-edge **master key**
  is generated at enrollment, **never transmitted**, validated fail-fast as 32 bytes (mirror
  secure_ledger), and stored with OS protection (0600, dedicated service user; OS keyring /
  `systemd-creds` / TPM where available) **separate from the vault file**. (R5)
- **Two separate SQLite databases: vault DB and state DB.** [Deepened] The vault (write-once
  per study, read-on-poll, PHI ciphertext) and the job-state store (write-hot during bulk runs)
  get **separate files** — separate write locks (vault never blocked by state churn), independent
  backup cadence, and stricter perms/retention on the vault. The connection/WAL/`busy_timeout`
  discipline is a **stated decision, not deferred**: WAL mode, one connection per operation
  (psycopg2-style discipline, threads never share), and compare-and-swap status claims (below).
- **Daemon owns the state DB exclusively; CLI talks over a localhost Unix socket.** [Deepened —
  reverses the original shared-file decision] WAL allows one writer + many readers, *not* two
  concurrent writers; CLI + daemon both writing the same file would serialize and hit
  `SQLITE_BUSY`, and the read-then-claim step would race across processes. Instead the daemon
  owns the state DB; the CLI submits `ingest`/`status` over a localhost **Unix domain socket**
  (file-permission scoped, no TCP, no FastAPI — a plain socket handler, which also sidesteps the
  lifespan route-registration gotcha). Every status transition is an atomic
  `UPDATE ... WHERE study_key=? AND status=?` gated on `rowcount==1`. (R3, R9, R10)
- **Edge↔central = outbound HTTPS only.** Forward via `POST /edge/studies`; results retrieved
  by **polling** `GET /edge/results`; status/audit pushed fire-and-forget. No inbound to the
  secure network. (R6, R7, R11)
- **Central pre-anon ingest is a thin new path, idempotent via the existing unique constraint.**
  [Deepened] `POST /edge/studies` writes bytes to MinIO first, then **`INSERT ... ON CONFLICT
  (org_id, study_instance_uid) DO NOTHING/UPDATE`** a `studies` row **at `status='anonymised'`**
  with the edge-supplied `alias_id`/`alias_study_uid`, `study_instance_uid = alias_study_uid`
  (central never learns the real UID), **no `alias_mappings` row** (no PHI), and `edge_id` set.
  The `ON CONFLICT` is load-bearing: it makes edge re-forward (after a crash) idempotent — must
  be tested (forward twice → one central row). Central routes on surviving non-PHI tags only. (R12)
- **Forwarding seam = gateway enqueues `FORWARD_JOBS` directly.** [Deepened — corrects "reuse
  `_dispatch_after_anonymised`"] That helper lives in the `anon_engine` worker (sync psycopg2 +
  redis) and is not importable by the async gateway; "verbatim reuse" was not implementable.
  The gateway evaluates routing on surviving tags and pushes `FORWARD_JOBS {org_id, alias_id,
  destination_id}` with its own async clients — smaller, honest seam; the existing forward_engine
  is unchanged. (R6)
- **Edge studies are kept out of central re-identification at the PRODUCERS, not the worker.**
  [Deepened — corrects the seam and its completeness] There are TWO result paths and **both** do
  an unconditional central ledger lookup that 404s for edge studies (silently failing the
  result): the C-STORE path enqueues `RESULT_INGEST_JOBS` from `dicom_scp/handler.py`, and the
  vendor-webhook path enqueues `REIDENTIFY_JOBS` from `gateway/app/routers/results.py`. Add
  `edge_id` to the study-row `SELECT` at **both** producers (`handler.py` result-match query and
  `results.py` webhook); for `edge_id IS NOT NULL`, **store the de-identified result and set
  `ai_result_available`** (an existing status — no new state, no CHECK change) and **do not
  enqueue** any re-identify/ingest job. `result_engine` stays untouched (strictly stronger
  regression safety). Result→study correlation still works: the vendor's SR carries the alias UID,
  which matches `study_instance_uid` (now = alias UID) in the existing match query. (R8, R12)
- **Poll-ack only after local-PACS delivery.** [Deepened] `GET /edge/results` lists studies in
  `ai_result_available` for the edge's org; the edge advances to `ai_result_delivered` (guarded
  conditional UPDATE) **only after** it confirms local PACS delivery — acking on download would
  silently lose a result if the edge crashes between download and delivery. (R7, R8)
- **Enrollment + edge auth, hardened.** [Deepened] `POST /edge/enroll` validates a **per-org,
  short-TTL/one-time enrollment secret** (not a permanent shared string) and issues an edge JWT
  signed with a **separate edge signing key** (not the shared `jwt_secret`) carrying
  `aud:"edge"`, `org_id`, `edge_id`, and a `jti`, with a **bounded lifetime + refresh/re-enroll**
  path. `require_edge` verifies `aud:"edge"` and checks a server-side **revocation list keyed on
  `edge_id`** (decommission/breach → flip a row). `get_current_user` must **reject `role:"edge"`
  / wrong audience** so an edge token cannot ride admin routes. Enrollment also returns the org's
  anonymisation profile(s); the edge caches them, defaulting to Strict. (R2, R9)
- **Packaging: native install primary, compose alternative.** [Deepened rationale] Primary is a
  `curl | sh` script that `uv`-installs `edge_agent` and registers a systemd daemon. Decisive
  factors: **no Docker-daemon dependency** (many clinical hosts won't get Docker approved),
  **systemd supervision** (restart/boot-persistence/journald) fits the long-running daemon, and
  **host-path key custody** is easier to reason about than a Docker volume. Explicit cost:
  in-place upgrade has a weaker rollback story than a compose image-tag swap — mitigated by the
  separate vault file (backed up before upgrade) and an installer that **never regenerates or
  overwrites an existing vault master key** (a PHI-loss footgun). Compose with a bind-mounted
  ingest dir remains the documented alternative. (The future C-STORE proxy is *not* a
  justification — it's a deferred v1 non-goal.)

## Open Questions

### Resolved During Planning

- **AI routing location (v1):** Central routes on surviving non-PHI tags (Option 1,
  user-confirmed). Edge-side routing deferred.
- **Vault & state store:** **Two** SQLite DBs at the edge (separate vault and job-state files),
  no Redis. Connection/WAL/`busy_timeout`/CAS-claim discipline decided (see Key Decisions). [Deepened]
- **CLI↔daemon coupling:** daemon owns the state DB; CLI talks over a **localhost Unix socket**
  (reverses the original shared-file idea — WAL doesn't allow two writers). [Deepened]
- **Crypto:** **per-record HKDF-derived keys (or AES-GCM-SIV)** in v1 — not random nonces on one
  master key. [Deepened — promoted from "deferred"]
- **Edge auth:** separate edge signing key + `aud:"edge"` + `edge_id`/`jti` + revocation list +
  bounded lifetime; `get_current_user` rejects edge tokens; per-org short-TTL enrollment secret.
  [Deepened — promoted from "deferred"]
- **Central result seam:** guard at **both** result producers (`handler.py`, `results.py`) on
  `edge_id`; edge studies land on the existing **`ai_result_available`** status and never enter
  re-identification; `result_engine` untouched. Forwarding via direct `FORWARD_JOBS` enqueue from
  the gateway (not `_dispatch_after_anonymised`). [Deepened]
- **Central ingest idempotency:** `ON CONFLICT (org_id, study_instance_uid)`. [Deepened]
- **PHI residual:** mandatory blocking `assess_phi_tags(strict=True)` before forward + scrub
  StudyDescription for edge studies; "no direct identifiers" (not "no PHI"). [Deepened]
- **Key recovery:** client-side wrapped/sealed key export at enrollment (central never sees it),
  ships in v1. [Deepened]
- **Packaging form factor:** native `uv` install + systemd daemon (primary); compose (alt);
  installer never overwrites an existing vault key. [Deepened rationale]

### Deferred to Implementation

- Exact installer/systemd unit mechanics, non-systemd fallback, and the upgrade/rollback
  procedure (vault backed up before upgrade; key preserved).
- Result-poll cadence/shape (fixed interval vs long-poll) and the exact correlation cursor
  (`since` watermark vs per-alias status scan).
- Edge-token lifetime/refresh interval and revocation-list storage location (central table).
- Final SQLite schemas for the two DBs (column-level) once code exists — the *model* and
  discipline are decided; only field-level details remain.
- Whether `study_key` HMAC uses the master key directly or a derived sub-secret (both close the
  reversibility gap; pick at implementation).
- mTLS for edge↔central (defense-in-depth beyond the aud-separation + revocation already in v1).
- Local-PACS delivery dedup mechanism (per-SOP delivery ledger vs documented reliance on the PACS
  treating a repeated SOPInstanceUID as a no-op).

## High-Level Technical Design

> *This illustrates the intended approach and is directional guidance for review, not
> implementation specification. The implementing agent should treat it as context, not code
> to reproduce.*

```mermaid
sequenceDiagram
    actor Admin
    participant CLI as radiantshield CLI
    participant Edge as Edge daemon (in secure network)
    participant Vault as Local SQLite vault (PHI)
    participant Central as Central gateway
    participant Vendor as AI vendor
    participant PACS as Local PACS

    Admin->>CLI: curl | sh  (install)
    CLI->>Central: POST /edge/enroll {enroll_secret}
    Central-->>CLI: edge JWT + anon profile(s)
    Note over CLI,Vault: generate local AES key (never sent)

    Admin->>CLI: radiantshield ingest /data --recursive
    CLI->>Edge: enqueue studies (SQLite rows = pending)
    loop per study (crash-safe, resumable)
        Edge->>Edge: anonymise() locally
        Edge->>Vault: encrypt + store PHI (alias_id)
        Edge->>Edge: assess_phi_tags(strict) gate (block on residual PHI)
        Edge->>Central: POST /edge/studies (de-identified only) [outbound]
        Central->>Central: INSERT ON CONFLICT @ anonymised, edge_id set,\nNO alias_mappings; enqueue FORWARD_JOBS
        Central->>Vendor: forward de-identified (existing pipeline)
    end

    Vendor-->>Central: AI result (de-identified)
    Central->>Central: at producer (handler/results.py): edge_id?\n-> store result + status=ai_result_available,\nNO reidentify job (result_engine untouched)

    loop poll (outbound-only)
        Edge->>Central: GET /edge/results?since=...
        Central-->>Edge: de-identified result(s) in ai_result_available
        Edge->>Vault: lookup PHI by alias_id (HKDF per-record key)
        Edge->>Edge: reidentify_dicom() locally
        Edge->>PACS: deliver (send_cstore / send_dicomweb)
        Edge->>Central: ack -> ai_result_delivered (only after PACS delivery)
    end
```

Invariant to preserve everywhere: **the only identifiers that cross to central are the alias
UUID and alias study UID.** The real `StudyInstanceUID` and all PHI live solely in the local
vault/state and are never transmitted.

## Implementation Units

### Phase 1 — Shared foundations

- [ ] **Unit 1: Promote `anonymise` + `reidentify` into `packages/shared`**

**Goal:** Make the pure anonymisation and re-identification logic importable by the edge
without depending on service packages.

**Requirements:** R4, R8

**Dependencies:** None.

**Files:**
- Create: `packages/shared/shared/anonymise.py` (moved), `packages/shared/shared/reidentify.py` (moved)
- Modify: `services/anon_engine/anon_engine/anonymise.py` (re-export shim),
  `services/result_engine/result_engine/reidentify.py` (re-export shim)
- Test: `packages/shared/tests/test_anonymise.py`, `packages/shared/tests/test_reidentify.py`
  (comprehensive), and slim re-export checks in the existing service test files

**Approach:** Lift the modules verbatim (they only need `pydicom` + `shared.validation`).
Preserve `pydicom.config.convert_wrong_length_to_UN = True` and the ordering invariant. Keep
re-export shims so existing services and their tests keep working (mirror the egress.py
promotion from 2026-06-08-001).

**Patterns to follow:** `packages/shared/shared/egress.py` + its re-export shim in
`forward_engine/egress.py`.

**Test scenarios:** anonymise output strips PHI + embeds alias in `0x0009`; re-export identity
(`anon_engine.anonymise.anonymise is shared.anonymise.anonymise`); reidentify re-injects PHI
and preserves private tags; existing anon_engine/result_engine suites stay green.

**Verification:** `uv run pytest packages/ services/anon_engine services/result_engine` passes.

- [ ] **Unit 2: Edge local vault + `EdgeSettings`**

**Goal:** A local encrypted PHI vault and the edge configuration object.

**Requirements:** R5

**Dependencies:** None (uses `shared.crypto`).

**Files:**
- Create: `services/edge_agent/edge_agent/vault.py`, `services/edge_agent/edge_agent/keymgr.py`
  (key load/derive/wrap), `services/edge_agent/edge_agent/settings.py`,
  `services/edge_agent/pyproject.toml` (with `[tool.uv.sources] shared = { workspace = true }`
  + `uv lock` — per the redis→webhooks learning), `services/edge_agent/edge_agent/__init__.py`,
  `services/edge_agent/tests/conftest.py` (with `sys.path.insert` per the uv-workspace learning)
- Test: `services/edge_agent/tests/test_vault.py`, `services/edge_agent/tests/test_keymgr.py`

**Approach:** [Deepened] **Vault is its own SQLite file** (separate from job-state — see Unit 6),
table `(alias_id PK, org_id, encrypted_phi BLOB, nonce BLOB, created_at)`. **Per-record key
derivation**: `record_key = HKDF(master_key, salt=alias_id)`; encrypt with `shared.crypto`
(each record key encrypts exactly once → nonce-collision risk ≈ 0), or AES-256-GCM-SIV.
`store(alias_id, org_id, phi_dict)` / `lookup(org_id, alias_id)`; idempotent insert; cross-org
mismatch returns "not found" (mirror secure_ledger). **The real-UID→alias mapping is stored in
this encrypted vault**, never in the plaintext state DB. New SQLite connection per call, WAL,
`busy_timeout`. `keymgr`: load master key with OS protection (0600/dedicated user;
keyring/`systemd-creds`/TPM where available) — **never co-located with or co-backed-up with the
vault file**; provide a **wrapped key export** (passphrase-sealed or Shamir-split) for
client-side backup (central never sees it). `decrypt` `InvalidTag` must propagate, never be
swallowed. `EdgeSettings(BaseAppSettings)`: central URL, edge token, master-key reference
(fail-fast 32-byte), local PACS target (AE/host/port or STOW URL + protocol), **separate vault
and state DB paths**, ingest concurrency.

**Patterns to follow:** `secure_ledger/app/routers/internal.py`, `secure_ledger/app/config.py`
fail-fast key validation, `shared.crypto`.

**Test scenarios:** round-trip encrypt→store→lookup with per-record HKDF key; two records use
distinct derived keys; tamper/wrong-key raises `InvalidTag` (not swallowed); cross-org lookup
returns nothing; missing key fails fast; wrapped-key export round-trips and central-side bytes
never contain the raw key; real-UID→alias mapping is only in the encrypted vault.

**Verification:** `uv run pytest services/edge_agent/tests/test_vault.py services/edge_agent/tests/test_keymgr.py` passes.

### Phase 2 — Central control plane (parallelizable once the contract is fixed)

- [ ] **Unit 3: Edge enrollment + auth + config fetch**

**Goal:** Central can enroll an edge and authenticate its requests; the edge receives its
operating config (anon profiles).

**Requirements:** R2, R9

**Dependencies:** None.

**Files:**
- Create: `services/gateway/app/routers/edge.py` (router; `POST /edge/enroll`, `GET /edge/config`),
  `infra/postgres/ledger/migrations/008b_edge_revocation.sql` (edge identity + revocation table)
- Modify: `services/gateway/app/dependencies.py` (add `require_edge`; make `get_current_user`
  reject `aud:"edge"` tokens), `services/gateway/app/config.py` (separate **edge signing key** +
  per-org enrollment secret), `services/gateway/app/main.py` (mount router)
- Test: `services/gateway/tests/test_edge.py`

**Approach:** [Deepened — security] `POST /edge/enroll` validates a **per-org, short-TTL/one-time
enrollment secret** (not a permanent shared string) and issues an edge JWT signed with a
**separate edge signing key** (NOT the shared `jwt_secret`), carrying `aud:"edge"`, `org_id`,
`edge_id`, `jti`, and a **bounded expiry** (+ a refresh/re-enroll path). `require_edge` verifies
the signature **and `aud:"edge"`** and checks a server-side **revocation list keyed on `edge_id`**.
`get_current_user` must **reject edge-audience tokens** so an edge token cannot ride admin/readonly
routes (and vice-versa). `GET /edge/config` returns the org's anonymisation profile(s) for caching.

**Execution note:** Implement the auth boundary (audience separation + revocation) test-first — it
is the credential blast-radius control.

**Patterns to follow:** `auth/app/routers/auth.py` `_issue_token` (but with a distinct key +
audience); `gateway/dependencies.py` `require_admin`; gateway router mounting in `main.py`.

**Test scenarios:** valid per-org secret → edge JWT with `aud:"edge"`/`edge_id`/`jti`; reused
one-time/expired secret → 401; edge token is **rejected** by `get_current_user` on a non-edge
route; admin token is rejected by `require_edge`; a revoked `edge_id` → 401 even with a valid
signature; config scoped to the token's org.

**Verification:** `uv run pytest services/gateway/tests/test_edge.py` passes.

- [ ] **Unit 4: Central pre-anonymised study ingest (`POST /edge/studies`) + `edge_id` migration**

**Goal:** Central accepts already-de-identified edge studies without re-anonymising, tracks
the alias without PHI, flags them edge-origin, and enters the existing forward pipeline.

**Requirements:** R6, R12

**Dependencies:** Unit 3 (`require_edge`).

**Files:**
- Create: `infra/postgres/ledger/migrations/008_edge_origin.sql` (`ADD COLUMN IF NOT EXISTS
  edge_id TEXT` + `CREATE INDEX IF NOT EXISTS ... ON studies (edge_id) WHERE edge_id IS NOT NULL`)
- Modify: `infra/postgres/ledger/init/01_schema.sql` (inline `edge_id` + partial index,
  byte-identical to the migration), `services/gateway/app/routers/edge.py` (`POST /edge/studies`)
- Test: `services/gateway/tests/test_edge.py`

**Approach:** [Deepened] Accept de-identified DICOM bytes (multipart, grouped by `alias_study_uid`)
plus `alias_id`. Follow the `upload_restore` ordering (`studies.py:420-559`): content-type gate →
size via sync `file.file.seek(0,2)` trick → **`put_object` to MinIO first** (`anonymised/{org_id}/
{alias_id}/...`) → then **`INSERT ... ON CONFLICT (org_id, study_instance_uid) DO NOTHING/UPDATE`**
a `studies` row at `status='anonymised'`, `study_instance_uid = alias_study_uid`, `edge_id` from the
token, **no `alias_mappings` write**. The `ON CONFLICT` makes edge re-forward idempotent (a crashed
edge re-POSTs the same alias → one row). **Forwarding seam:** evaluate routing on surviving non-PHI
tags and **enqueue `FORWARD_JOBS {org_id, alias_id, destination_id}` directly** with the gateway's
async clients — do **not** import `_dispatch_after_anonymised` (sync worker fn, not callable from
async gateway). No new central study status. Error envelope `_err(code, message)`.

**Patterns to follow:** `gateway/app/routers/studies.py:420-559` upload/MinIO-first ordering +
conditional-UPDATE rowcount check; existing `FORWARD_JOBS` payload shape. Migration discipline per
CLAUDE.md gotcha #8 (manual apply + init update; mirror the existing partial-index convention at
`01_schema.sql:83-85`).

**Test scenarios:** ingest inserts a row at `anonymised` with `edge_id` set and **no**
`alias_mappings` row; `study_instance_uid` equals the alias UID (real UID never received);
**re-POST of the same alias yields exactly one `studies` row** (ON CONFLICT); `FORWARD_JOBS` is
enqueued with the matched `destination_id`; non-edge token → 403; migration is idempotent on
double-apply.

**Verification:** `uv run pytest services/gateway/tests/test_edge.py` passes; migration runs twice
without error.

- [ ] **Unit 5: Guard both result producers + poll endpoints (edge-origin results)**

**Goal:** Central holds de-identified AI results for edge studies and exposes them for outbound
polling; central **never** enters re-identification for edge-origin studies (which would 404 on
the absent ledger and silently fail the patient's result).

**Requirements:** R7, R8, R12

**Dependencies:** Unit 4 (`edge_id` flag).

**Files:**
- Modify: `services/gateway/app/routers/results.py` (vendor-webhook producer — the **only**
  `REIDENTIFY_JOBS` enqueuer, ~line 220; add `edge_id` to the study `SELECT` ~line 114),
  `services/dicom_scp/dicom_scp/handler.py` (C-STORE result producer — add `edge_id` to the
  result-match `SELECT` ~line 69, branch before the `RESULT_INGEST_JOBS` enqueue ~line 153),
  `services/gateway/app/routers/edge.py` (`GET /edge/results`, `GET /edge/results/{alias_id}`,
  ack endpoint)
- Test: `services/gateway/tests/test_edge.py`, `services/gateway/tests/test_results.py`,
  `services/dicom_scp/tests/test_handler.py`

**Approach:** [Deepened — corrected seam] Guard at the **producers**, not the worker. Both result
paths do an unconditional central `ledger_client.lookup()` that 404s for edge studies. For
`edge_id IS NOT NULL`: store the de-identified result to MinIO and set status to the **existing
`ai_result_available`** (no new state, no CHECK change), and **do not enqueue** `REIDENTIFY_JOBS`
(gateway webhook) or `RESULT_INGEST_JOBS` (dicom_scp handler). `result_engine` is left **entirely
untouched** (stronger than a worker-level guard — there is no central code-path change to regress).
Result→study correlation is unaffected: the vendor's SR carries the alias UID, matched by the
existing `WHERE study_instance_uid = %s OR alias_study_uid = %s` query (handler.py) now that
`study_instance_uid = alias UID`. `GET /edge/results` lists `ai_result_available` studies for the
token's org (since-watermark); `GET /edge/results/{alias_id}` streams the de-identified bytes
(model after studies download streaming). **Ack advances `ai_result_available → ai_result_delivered`
via a guarded conditional UPDATE and is only called by the edge AFTER local PACS delivery** (Unit 9)
— acking on download would lose a result on an edge crash before delivery.

**Patterns to follow:** existing study-row `SELECT` in `results.py` and the result-match query in
`handler.py`; streaming downloads in `gateway/app/routers/studies.py`; existing `ai_result_*`
statuses in `01_schema.sql`.

**Test scenarios:** an edge-origin result on the **webhook** path is stored + set
`ai_result_available` and **no `REIDENTIFY_JOBS` enqueued**; an edge-origin result on the
**C-STORE** path is stored + `ai_result_available` and **no `RESULT_INGEST_JOBS` enqueued**;
a **non-edge** study still enqueues + re-identifies centrally (regression on both paths); poll
lists only the org's `ai_result_available`; result stream returns de-identified bytes; ack
advances to `ai_result_delivered` and the study drops off the poll list; double-ack is a no-op.

**Verification:** `uv run pytest services/gateway services/dicom_scp services/result_engine` passes.

### Phase 3 — Edge agent (data plane)

- [ ] **Unit 6: Edge durable state store + status machine + crash recovery**

**Goal:** A resumable, idempotent local job/state store for bulk runs.

**Requirements:** R3, R10

**Dependencies:** Unit 2.

**Files:**
- Create: `services/edge_agent/edge_agent/state.py`
- Test: `services/edge_agent/tests/test_state.py`

**Approach:** [Deepened] **Separate SQLite file from the vault.** `edge_studies(study_key PK,
alias_id UNIQUE NOT NULL, alias_study_uid UNIQUE NOT NULL, org_id, status NOT NULL, file_count,
files_anonymised, claimed_at, updated_at)`. **`study_key = HMAC-SHA256(keyed by a vault-derived
secret, real StudyInstanceUID)`** — a plain SHA-256 of a UID is reversible/PHI-adjacent; the keyed
HMAC is non-reversible and useless if the state file is copied without the key. **Allocate
`alias_id`/`alias_study_uid` once at `pending`** (same txn as the dedup check) and **reuse on
resume — never regenerate** (regenerating mid-study creates two central studies or drops images).
Status lifecycle `pending → anonymising → anonymised → forwarding → forwarded → result_pending →
delivered`, plus a **distinct, non-recoverable `failed`** (so a poison study isn't re-queued
forever). **Every transition is a compare-and-swap** `UPDATE ... WHERE study_key=? AND status=?`
counting only `rowcount==1` as the claim (prevents double-issue under the ingest-concurrency knob
and across the daemon's loops). Status-based startup recovery re-queues only in-progress states.
WAL mode, `busy_timeout`, new connection per operation. The daemon owns this DB exclusively (CLI
reaches it via the Unix socket — Unit 10).

**Patterns to follow:** `anon_engine/main.py` `_recover_orphaned_jobs` / `_scan_stale_*` and the
conditional-UPDATE `rowcount==1` guard (e.g. `_update_ai_completed`); `shared.study_status` for
the shared lifecycle portion.

**Test scenarios:** alias IDs allocated once and **reused** across a simulated crash+resume (never
regenerated); CAS claim — two concurrent claimers, only one wins (`rowcount==1`); re-enqueue of a
completed `study_key` is a no-op; in-progress rows recovered on startup; `failed` rows are **not**
re-queued; `study_key` is a keyed HMAC (same UID + different key → different key; not a bare digest).

**Verification:** `uv run pytest services/edge_agent/tests/test_state.py` passes.

- [ ] **Unit 7: Folder ingest pipeline (scan → anonymise → vault → enqueue forward)**

**Goal:** Recursive folder ingest that anonymises locally, vaults PHI, and queues de-identified
studies for forwarding, with progress.

**Requirements:** R3, R4, R5

**Dependencies:** Units 1, 2, 6.

**Files:**
- Create: `services/edge_agent/edge_agent/ingest.py`, `services/edge_agent/edge_agent/profiles.py`
- Test: `services/edge_agent/tests/test_ingest.py`

**Approach:** [Deepened] Walk the directory, parse headers, group by `StudyInstanceUID`. **Allocate
`alias_id`/`alias_study_uid` once via `state` at `pending` and reuse on resume** (Unit 6) — do not
regenerate per attempt. Apply `shared.anonymise` with the cached profile (default Strict), store
PHI via the local vault (per-record HKDF key, Unit 2), write de-identified bytes to a local staging
dir, track per-file progress (`files_anonymised`), and advance state. Compute manifest SHA-256
(copy `anon_engine`'s pure helper). **Mandatory, BLOCKING `assess_phi_tags(strict=True)` gate**
before a study is eligible to forward — a study failing the gate goes to `failed`, never forwards
(this is the safety net for residual identifiers). **Scrub StudyDescription** (and other retained
free-text) for edge studies so it can't carry PHI to central/vendors; routing relies on
Modality/BodyPart, not free text. Progress reported via state rows (CLI polls over the Unix socket).

**Execution note:** Implement the per-study anonymise+vault+PHI-gate step test-first — it is the
PHI boundary and must be proven before wiring I/O.

**Patterns to follow:** `anon_engine/main.py` `_process_job` step sequence (read → anonymise →
manifest → vault store → status), reimplemented on local FS + SQLite; `shared.validation.assess_phi_tags`.

**Test scenarios:** recursive scan groups multi-file studies; PHI vaulted and de-identified output
has no PHI tags + carries the alias block; **the strict PHI gate blocks a study with residual PHI
(→ `failed`, not forwarded)**; StudyDescription is scrubbed in the forwarded bytes; corrupt/non-DICOM
files skipped with a recorded error; re-run does not reprocess completed studies and **reuses the
same alias IDs**; interrupted run resumes from per-file progress.

**Verification:** `uv run pytest services/edge_agent/tests/test_ingest.py` passes; a fixture folder
fully de-identifies with PHI present only in the local vault and the strict gate green.

- [ ] **Unit 8: Forward-to-central loop (outbound, retry-on-unreachable)**

**Goal:** Transmit de-identified studies to central, resilient to central being unreachable.

**Requirements:** R6, R7, R11

**Dependencies:** Units 4, 6, 7.

**Files:**
- Create: `services/edge_agent/edge_agent/forward.py`
- Test: `services/edge_agent/tests/test_forward.py`

**Approach:** Claim `forwarding` rows, POST de-identified bytes to `POST /edge/studies` with the
edge JWT (outbound HTTPS). On success advance to `forwarded` and emit a de-identified
status/audit event (fire-and-forget). On failure leave the row claimable and back off
(exponential), so a long bulk run survives central downtime. Never include the real UID/PHI in
the payload (assert this in tests).

**Patterns to follow:** `shared.event_publisher` fire-and-forget; `result_ingest.py`
retry-with-backoff; the outbound-HTTP learning (redis→webhooks post-mortem).

**Test scenarios:** successful forward advances status + emits event; 5xx/connection error
retries with backoff and does not lose the study; payload contains only alias identifiers (no
real StudyInstanceUID, no PHI tags).

**Verification:** `uv run pytest services/edge_agent/tests/test_forward.py` passes.

- [ ] **Unit 9: Result-poll + re-identify + deliver-to-local-PACS loop**

**Goal:** Poll central for de-identified results, re-identify locally, deliver to the local PACS.

**Requirements:** R7, R8

**Dependencies:** Units 1, 2, 5, 6.

**Files:**
- Create: `services/edge_agent/edge_agent/results.py`, `services/edge_agent/edge_agent/delivery.py`
- Test: `services/edge_agent/tests/test_results.py`

**Approach:** [Deepened] Poll `GET /edge/results` (outbound), download each via
`GET /edge/results/{alias_id}`, `vault.lookup` PHI by `alias_id`, `shared.reidentify_dicom`,
deliver to the configured local PACS via `shared.egress` (`send_cstore`/`send_dicomweb`), advance
state to `delivered`, then **ack central → `ai_result_delivered` only after delivery succeeds**
(never on download). Retry/backoff on delivery failure. **Local-PACS delivery is the one step no
unique constraint protects** — a crash between "delivered" and "acked" must not duplicate images:
record per-SOP delivery completion (a small delivered-SOP ledger) or document reliance on the PACS
treating a repeated SOPInstanceUID as a no-op. Missing vault entry → `failed` + loud log (never a
silent drop; this is an unrecoverable-PHI signal).

**Patterns to follow:** `result_ingest.py` full re-id→deliver path incl. retry; `shared.egress`.

**Test scenarios:** polled result re-identifies with vaulted PHI and delivers via the configured
protocol; **ack fires only after PACS delivery** (crash before delivery → result still pollable,
not lost); re-delivery of an already-delivered SOP does not duplicate (per-SOP guard); missing
vault entry → `failed` + loud log; delivery failure retries with backoff.

**Verification:** `uv run pytest services/edge_agent/tests/test_results.py` passes.

### Phase 4 — CLI, daemon wiring, and install

- [ ] **Unit 10: CLI + daemon entry points**

**Goal:** The `radiantshield` CLI and the long-running daemon that runs the three loops.

**Requirements:** R1, R3, R9, R10

**Dependencies:** Units 2, 6, 7, 8, 9.

**Files:**
- Create: `services/edge_agent/edge_agent/cli.py`, `services/edge_agent/edge_agent/main.py`
  (daemon), console-script entry points in `services/edge_agent/pyproject.toml`
  (`radiantshield`, `radiantshield-agent`)
- Test: `services/edge_agent/tests/test_cli.py`

**Approach:** [Deepened] Daemon (`radiantshield-agent`) **owns both SQLite DBs**, runs the
ingest/forward/poll loops as threads with startup recovery (mirror `result_engine/main.py`
multi-loop shape), and exposes a **localhost Unix-domain-socket control surface** (plain socket
handler — not FastAPI, avoiding the lifespan route gotcha). CLI (Typer/Click) is a **thin client
over that socket**: `enroll` (calls `/edge/enroll`, generates the master key + emits the wrapped
backup, fetches config), `ingest <dir> --recursive` (submits an ingest request; streams progress
the daemon reports back), `status`, `logs`, `start`/`stop` (manage the systemd service). The CLI
**does not open the state DB** (single-writer = the daemon).

**Patterns to follow:** `result_engine/main.py` loop/thread bootstrap + `configure_logging` at
module level (single process).

**Test scenarios:** `enroll` stores the edge token + generates a key that is **never** sent in any
request and emits a wrapped backup; `ingest` over the socket enqueues the right study rows and
reports progress/summary; `status` reflects state counts; CLI handles "not enrolled" / "daemon not
running" gracefully; CLI never writes the state DB directly.

**Verification:** `uv run pytest services/edge_agent/tests/test_cli.py` passes; `radiantshield
ingest` against a fixture folder drives studies to `forwarded` with a running daemon.

- [ ] **Unit 11: One-command install + packaging + docs**

**Goal:** A single command installs and starts the edge node on a client server.

**Requirements:** R1

**Dependencies:** Unit 10.

**Files:**
- Create: `scripts/install-edge.sh` (curl|sh target: checks prereqs, `uv`-installs `edge_agent`,
  registers + starts the daemon service, prompts for enrollment), `services/edge_agent/Dockerfile`
  + a compose snippet (documented alternative), `docs/edge/README.md` (install + enroll + ingest
  runbook)
- Modify: `docs/PROJECT_OVERVIEW.md` (add the edge node to the service map)
- Test: shell lint / a smoke check that the installer is idempotent and fails clearly on missing
  prereqs (no heavy integration test in this unit)

**Approach:** [Deepened] Native install primary (uv + systemd) — justified by Docker-daemon
absence on locked-down clinical hosts, systemd supervision, and host-path key custody (NOT the
deferred C-STORE proxy). The installer is idempotent and **must never regenerate or overwrite an
existing vault master key** (PHI-loss footgun) and must not clobber the vault DB on re-run/upgrade.
Document the upgrade/rollback procedure (back up the separate vault file first; key preserved).
Compose with a bind-mounted ingest dir is the documented container alternative (apply the
healthcheck learning if used).

**Patterns to follow:** repo Docker two-stage uv template; CLAUDE.md base-image constraints
(glibc `python:3.12-slim-bookworm`, no Alpine).

**Test scenarios:** installer re-run is idempotent and **leaves an existing vault key + vault DB
untouched**; missing prereq fails with a clear message; post-install `radiantshield status`
reports healthy.

**Verification:** Fresh-VM (or container) dry-run: one command → running daemon →
`radiantshield enroll` → `radiantshield ingest` succeeds end-to-end against a test central.

## System-Wide Impact

- **Interaction graph:** New `/edge/*` gateway routes. Central de-identify guards land at **two
  producers** — `gateway/app/routers/results.py` (the only `REIDENTIFY_JOBS` enqueuer) and
  `dicom_scp/handler.py` (the `RESULT_INGEST_JOBS` enqueuer). `result_engine`, `anon_engine`, and
  `forward_engine` are **unchanged**. Forwarding for edge studies is a direct `FORWARD_JOBS` enqueue
  from the gateway (not the sync worker `_dispatch_after_anonymised`).
- **Error propagation:** Edge loops are independently retriable; central unreachability must not
  lose studies (durable SQLite state + CAS claims). `decrypt_phi` `InvalidTag` and missing-vault on
  re-id surface loudly (unrecoverable-PHI signal), never a silent drop. **Critical failure mode
  closed:** without the producer guards, an edge study's AI result hits the central ledger lookup,
  404s, and is marked `ai_result_failed` — a silent patient-result loss. The guards prevent the
  enqueue entirely.
- **State lifecycle risks:** Alias IDs allocated once at `pending` and reused on resume (never
  regenerated → no duplicate central studies / dropped images). Re-forward idempotency rests on the
  central `ON CONFLICT (org_id, study_instance_uid)` — load-bearing, tested. Local-PACS re-delivery
  is the one duplicate no DB constraint catches (per-SOP delivery guard, Unit 9). Edge studies move
  through existing statuses only and land on `ai_result_available` for poll — they must **never**
  enter `reidentifying`/`results_received` (which trigger the ledger lookup).
- **API surface parity:** The de-identified-only invariant must hold on every edge→central call
  (no real `StudyInstanceUID`, no PHI tags, scrubbed StudyDescription) — asserted in forward tests
  AND enforced at runtime by the mandatory strict PHI gate (Unit 7).
- **Data-model consumers:** Edge `studies` rows have **no `alias_mappings` row** and
  `study_instance_uid = alias UID`. Any dashboard/audit query that joins `studies → alias_mappings`
  (e.g. a "re-identifiable?" indicator) must render "edge-managed / no central PHI" for
  `edge_id IS NOT NULL` rather than erroring or showing "missing". `TRUNCATE studies, alias_mappings`
  (demo-reset) stays consistent.
- **Integration coverage:** A full edge→central→vendor→poll→re-id→PACS round-trip is only proven
  end-to-end (unit tests mock each hop) — include a manual/integration verification using the
  `ai_vendor_simulator` and PACS Simulator, asserting central holds zero PHI for the edge study.

## Risks & Dependencies

[Deepened — security review classified these v1-must-fix vs acceptable-to-defer.]

**Must fix in v1 (blocking for a PHI product):**
- **AES-GCM nonce reuse = catastrophic PHI break.** One master key + random 12-byte nonces at bulk
  volume approaches the GCM birthday bound; a reuse leaks plaintext-XOR (PHI) and enables auth-tag
  forgery. *Mitigation (Unit 2):* per-record key via `HKDF(master_key, salt=alias_id)` (each key
  encrypts once) or AES-256-GCM-SIV. Not deferrable.
- **Edge JWT blast radius.** Signing edge tokens with the shared `jwt_secret` makes a leaked
  edge token (on a lower-trust client host) equivalent to a leaked central admin-signing key, with
  no revocation. *Mitigation (Unit 3):* separate edge signing key, `aud:"edge"`, `edge_id`/`jti`,
  bounded lifetime + refresh, per-edge revocation list, and `get_current_user` rejecting edge
  tokens. Per-org short-TTL enrollment secret (not a permanent shared string).
- **Vault key at rest co-located with ciphertext.** A master key sitting in a systemd
  `Environment=`/`.env` next to the vault file means host compromise = total PHI loss. *Mitigation
  (Unit 2/11):* key not stored plaintext beside the vault (0600 + dedicated user min; keyring/
  `systemd-creds`/TPM where available); key and vault **never co-backed-up**; installer never
  overwrites the key.
- **Residual identifiers reaching central/vendors.** "No PHI" is overstated — dates are
  shifted-not-removed (quasi-identifier) and StudyDescription is retained for routing and commonly
  contains names/accession in the wild. *Mitigation (Unit 7):* mandatory **blocking**
  `assess_phi_tags(strict=True)` gate + scrub StudyDescription; reword guarantee to "no direct
  identifiers / Limited-Dataset-grade".
- **Silent patient-result loss.** Edge results hitting central re-identification 404 and get
  marked `ai_result_failed`. *Mitigation (Unit 5):* guard both producers; never enqueue
  re-identify/ingest for edge studies.

**Acceptable to defer (state as residual risk):**
- **Key loss + lost backup = permanently unrecoverable PHI.** v1 ships a **client-side wrapped key
  export** at enrollment (central never sees it); true central envelope-escrow is deferred. State
  explicitly in the runbook.
- **mTLS for edge↔central** — the aud-separation + revocation close the critical gaps; mTLS is
  defense-in-depth, deferred.
- **Counter/monotonic nonces / key rotation cadence** — HKDF-per-record already removes the nonce
  risk; rotation mechanics deferred.

**Other risks / dependencies:**
- **Routing limitation (Option 1):** rules on ReferringPhysicianName/InstitutionName won't fire for
  edge studies (those tags are stripped). Documented; edge-side routing is the future fix.
- **Migration realism:** `008_edge_origin.sql` uses `ADD COLUMN IF NOT EXISTS` + partial index
  `WHERE edge_id IS NOT NULL`, applied manually and mirrored byte-identically in the init schema
  (CLAUDE.md gotcha #8). Column add is lock-free; no CHECK change (existing statuses reused).
- **Build dependency:** adding `shared` to `edge_agent` needs the `[tool.uv.sources]` block +
  `uv lock` (per the redis→webhooks post-mortem) or the build breaks; new test packages need a
  `conftest.py` with `sys.path.insert` (per the uv-workspace learning).
- **`study_key` reversibility:** a bare SHA-256 of a StudyInstanceUID is dictionary-reversible;
  v1 uses a keyed HMAC (Unit 6).

## Documentation / Operational Notes

- New `docs/edge/README.md` install + enroll + ingest runbook; update `docs/PROJECT_OVERVIEW.md`
  service map and CLAUDE.md (new `edge_agent` member, install command).
- Operational guidance: vault backup (separate from the key), key custody + wrapped-key-export
  recovery, the "key + backup lost = unrecoverable PHI" warning, log locations, how to resume an
  interrupted bulk run, and how to verify "no direct identifiers on the wire" (the strict-gate
  invariant). State the host trust boundary as the top hardening item.

## Alternative Approaches Considered

- **Edge routes to AI vendors directly** (rejected in brainstorm) — better data isolation but
  central loses its AI-router role; revisit if direct-to-vendor egress is required.
- **Reuse central platform on-prem (full stack) instead of a slim edge** — heavier footprint;
  rejected in favor of a slim node + control-plane split.
- **Redis at the edge for the job queue** — rejected to keep the install minimal; SQLite +
  status-based recovery gives the same crash-safety with one fewer service.
- **docker-compose bundle as primary install** — viable, but bulk-folder host access and the
  future C-STORE proxy bind are cleaner with a native install; kept as the documented alternative.

## Phased Delivery

- **Phase 1 (Units 1–2):** shared foundations + local vault — unblock everything, low risk.
- **Phase 2 (Units 3–5):** central control plane — can land behind the edge JWT before any edge
  code ships; independently testable.
- **Phase 3 (Units 6–9):** edge data plane — the bulk of the new behavior.
- **Phase 4 (Units 10–11):** CLI, daemon wiring, install — makes it a product a client can run.
- A thin **end-to-end milestone** (one folder → de-identified at edge → forwarded → result polled
  → re-identified → delivered to local PACS) should be exercised after Phase 3/Unit 10 using the
  existing simulators before polishing the installer.

## Sources & References

- **Origin document:** [docs/brainstorms/2026-06-09-edge-cli-bulk-anonymization-requirements.md](docs/brainstorms/2026-06-09-edge-cli-bulk-anonymization-requirements.md)
- Reuse anchors: `packages/shared/shared/{crypto,egress,validation,study_status,settings}.py`,
  `services/anon_engine/anon_engine/anonymise.py`, `services/result_engine/result_engine/reidentify.py`
- Central patterns: `services/gateway/app/{main,dependencies}.py`, `services/auth/app/routers/auth.py`,
  `services/secure_ledger/app/routers/internal.py`, `services/dicom_scp/dicom_scp/handler.py`
- Prior plan reused: `docs/plans/2026-06-08-001-feat-stow-rs-everywhere-delivery-plan.md`
- Learnings: `docs/solutions/test-failures/uv-workspace-pytest-fastapi-asgi-lifespan-2026-03-31.md`,
  `docs/solutions/integration-issues/redis-to-http-webhooks-refactor-2026-04-02.md`,
  `docs/solutions/build-errors/docker-compose-healthcheck-postgres-minio-2026-03-31.md`
