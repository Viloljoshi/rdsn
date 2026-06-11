---
date: 2026-06-05
topic: bulk-dicom-import-export
status: design / recommended implementation
supersedes-context: docs/brainstorms/2026-06-04-001-bulk-dicom-import-export-requirements.md
---

# Bulk DICOM Import / Export — Recommended Implementation (On-Prem)

> 🏥 = a decision made **specifically because RadiantShield runs on-premise inside
> the hospital**. These markers flag where the deployment model changed the design.

## Context — why this doc

RadiantShield's per-study "anonymise → hand to AI vendor → re-identify" pipeline is
built and proven. We now need **bulk import** (high-volume ingest for anonymisation —
how Lumis will trial the product) and **bulk export** (handing many anonymised studies
to an AI vendor at once and correlating results back to the right aliases).

This builds on the approaches in
[the requirements brainstorm](brainstorms/2026-06-04-001-bulk-dicom-import-export-requirements.md)
(A protocol-streaming, B package+manifest, C shared bucket, D batch control-plane) and
re-evaluates them through the **on-prem lens**, because production is a hospital-hosted
install — not our SaaS. (Roadmap basis:
[enterprise-ai-routing brainstorm](brainstorms/2026-04-11-001-enterprise-ai-routing-platform-requirements.md)
— *"Install on-premise … each hospital gets its own instance"*; requirements doc §9/§13.)

## The on-prem framing (the lens that changes the answers)

The entire stack — gateway, workers, both Postgres DBs, MinIO, Valkey — runs inside the
hospital's network. That single fact reshapes the trade-offs:

- 🏥 **Raw DICOM never leaves the building.** Import is intra-LAN; only *anonymised* data
  ever egresses. This is the core privacy win and it makes import low-risk by construction.
- 🏥 **No cloud / cross-account IAM and no internet-reachable storage by default.** The
  hospital's MinIO sits behind their firewall. This heavily **demotes Approach C** and
  changes how export hand-off works (no naive presigned URLs to the open internet).
- 🏥 **Storage is the hospital's own disk.** Package sizes, retention, and lifecycle are
  *their* hardware budget — chunking and a retention policy are mandatory, not optional.
- 🏥 **One modest server, single worker per service today.** Bulk parallelism is bounded
  by their box → we need backpressure, queue-depth limits, and crash-resumable jobs (the
  orphan-recovery pattern already in `anon_engine`/`restore_engine`).

## What already exists (reuse, do not rebuild)

| Capability | Where | Reused for bulk as-is |
|---|---|---|
| C-STORE ingest → `originals/`, enqueue `anon_jobs` | `dicom_scp/handler.py` | Import transport |
| ZIP/folder upload with **atomic study grouping** | `pacs_simulator/app/main.py` (`PK` magic + StudyInstanceUID grouping) | Bulk-ingest unpack logic |
| Anonymise ("masking") + reversible PHI map | `anon_engine` + Secure Ledger | Unchanged — all bulk funnels here |
| Egress STOW-RS / C-STORE SCU | `forward_engine/egress.py`, `ai_destinations` table | Per-study export default |
| **Assurance gate** (`assess_phi_tags` before egress) + SSRF check | `forward_engine`, `gateway/destinations.py` | PHI-safety guarantee |
| Result ingest + re-identify | `result_engine` | Result return |
| Streaming ZIP download (no memory buffering) | `GET /studies/{alias}/anonymised` via `stream_zip` | Package assembly |

The bulk problem is **scaling + orchestration + packaging on top of solid primitives**,
not greenfield.

---

## Recommended implementation

The cleanest fit is **D (Batch control plane) wrapping a default of A (per-study
streaming), with B (package + manifest) as the offline hand-off mode** — the brainstorm's
hybrid, but with the on-prem adjustments below. 🏥 **Approach C is dropped as a default.**

### 1. Import  *(POC priority — this is how Lumis trials it)*

**Best implementation: large ZIP/folder upload + a watched MinIO "inbox" bucket, both
funnelling into the existing `anon_jobs` pipeline.**

- A **bulk-ingest worker** accepts a large ZIP/TAR (via a gateway endpoint) **or** polls a
  dedicated `inbox/` MinIO prefix, unpacks, groups files by `StudyInstanceUID` (reuse the
  proven atomic-grouping logic), writes `originals/{org}/{study}/…`, and enqueues
  `anon_jobs`. Anonymisation, assurance, and audit are **untouched**.
- Backpressure: cap concurrent unpacks / queue depth so a 100k-file drop can't exhaust the
  box. Resume on restart via the existing `*_processing` orphan-recovery pattern.
- 🏥 **Why inbox-bucket/ZIP and not cross-account pull:** there is no cloud account to share
  — the source PACS and our MinIO are on the same LAN. A local inbox prefix or a direct
  upload is the natural intra-hospital channel; raw DICOM stays inside the firewall.
- **Phase-2 option — pull from the hospital PACS** via DICOM Query/Retrieve (C-MOVE/C-GET).
  🏥 Attractive on-prem because it's a same-network pull (no internet hop), but it needs a
  Q/R SCP the platform doesn't have yet — defer past the POC.

### 2. Export  *(hand anonymised studies to the AI vendor)*

**Default: per-study streaming (Approach A)** through `forward_engine` — the assurance
gate, retries, and result-return are already per study, so failure granularity is
excellent (one bad study ≠ failed batch).

**Plus: package + manifest mode (Approach B)** for vendors who want an offline/contractual
artifact — a (chunked) ZIP/TAR of many anonymised studies + a `manifest.json`
(`alias_id → files, SHA-256, study count`) written to `processed/exports/`.

On-prem-specific export rules:

- 🏥 **Export is the *only* point data crosses the hospital boundary** → the **assurance
  gate must run before any packaging or egress**. Only clean (anonymised) DICOM leaves.
  This is the single most important PHI-safety invariant for bulk.
- 🏥 **No naive presigned URLs.** On-prem MinIO is firewalled; a presigned URL to it is not
  internet-reachable. Hand-off to a cloud vendor must use a **controlled egress** — an
  SFTP / managed-file-transfer drop, or a presigned endpoint exposed through the hospital's
  **DMZ** with short expiry — a deliberate, audited boundary crossing, not a public link.
- 🏥 **Approach C (cross-account shared bucket) is not viable** unless the vendor also runs
  inside the hospital; there's no cross-account IAM to an on-prem MinIO. Keep it only as a
  future option for cloud-native vendors.

### 3. Orchestration — first-class Batch entity (Approach D)

A `batches` table ties it together regardless of transport:

- Bulk import creates a `batch`; every study tagged `batch_id`.
- Bulk export selects N studies of a batch → fans out `forward_jobs` (A) **or** assembles a
  package (B), tracking per-study + aggregate state (`X of N forwarded`, partial-failure
  retry, idempotent resume).
- **Result correlation**: `batch_id` ↔ `manifest` ↔ `alias_id`, so a returned results batch
  re-identifies cleanly. Extend `return_method` with a batch-aware mode.
- Fits the existing queue/worker/audit patterns exactly and gives operators progress +
  per-study + per-batch audit.

---

## On-prem decisions, consolidated

| Decision | Cloud-SaaS choice | 🏥 On-prem choice | Why |
|---|---|---|---|
| Import channel | Cross-account bucket pull | **ZIP upload / local inbox prefix** | No shared cloud account; same-LAN as PACS |
| Raw originals location | Vendor cloud | **Hospital MinIO only, never egresses** | Zero-access — raw PHI stays in building |
| Export hand-off | Public presigned URL | **SFTP/MFT or DMZ endpoint, short expiry** | On-prem storage is firewalled |
| Shared-bucket export (C) | Default at scale | **Dropped** (future, cloud vendors only) | No cross-account IAM to on-prem MinIO |
| Parallelism | Autoscale workers | **Bounded + backpressure + resumable** | Single modest server, single worker/service |
| Package retention | Cloud lifecycle policy | **Mandatory local retention/lifecycle** | Consumes the hospital's own disk |
| At-rest crypto | Vendor-managed keys | **Hospital KMS/HSM (see below)** | Vendor must not hold keys |

## PHI-safety & encryption

- **Assurance gate before every export** (package build *and* per-study egress) — bulk must
  not weaken the "only clean DICOM leaves" guarantee. Reuse `assess_phi_tags()` unchanged.
- 🏥 **At-rest envelope encryption under the hospital's KMS/HSM** for `originals/` and any
  export package — the platform calls their key vault but never holds the master key
  (matches the zero-access design: vendor/devs can't read PHI at rest).
- 🏥 **Recipient-seal export packages** (X25519 sealed box) to the receiving vendor's public
  key when handed off the box, so the artifact is unreadable in transit/at rest by anyone
  but the intended vendor — envelope as the floor, recipient-sealing on the last mile.
- The Secure Ledger re-identification path is reused untouched — that's where the reversible
  PHI risk lives, so neither bulk mode goes near it.

## Data-model & worker additions (sketch)

- `batches` (id, org_id, kind import|export, status, counts, manifest_key, created_at).
- `studies.batch_id` (nullable FK).
- New workers: `bulk_ingest` (unpack→originals→`anon_jobs`), `bulk_export` (select→assure→
  package/fan-out→manifest). Both follow the existing `BLMOVE` + orphan-recovery worker
  pattern; no new infra.
- `manifest.json` per export: `{ batch_id, studies: [{alias_id, files:[{name, sha256}]}], count }`.

## Suggested phasing

1. **POC:** ZIP/folder bulk import → existing anon pipeline; per-study streaming export (A).
   Enough for the Lumis trial. 🏥 Entirely intra-hospital, no egress design needed yet.
2. **Production:** `batches` control plane (D) + package/manifest export (B) + controlled
   egress (SFTP/DMZ); hospital-KMS envelope encryption.
3. **Later:** pull-from-PACS via C-MOVE (import); shared-bucket (C) for any cloud-native vendor.

## Open questions (decide before Phase 2)

- Does the AI vendor run a **live receiver** (A/C) or want an **offline package** (B)? Shapes export.
- **How do bulk results return and correlate?** Likely a batch-aware `return_method` keyed by manifest/`batch_id`.
- Expected **batch sizes** (study count + total GB) → chunking thresholds and 🏥 the hospital's disk retention policy.
- Vendor cloud vs on-prem presence → whether Approach C ever applies.
