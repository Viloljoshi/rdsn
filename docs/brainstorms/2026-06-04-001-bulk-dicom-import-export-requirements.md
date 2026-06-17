---
date: 2026-06-04
topic: bulk-dicom-import-export
status: exploration
---

# Bulk Import / Export of DICOM for AI Vendor Handoff

## Problem Frame

RadiantShield's "masked/hidden data → AI vendor" flow already exists, but it is
modelled **per study**. We need to handle **bulk** import (high-volume ingest of
DICOM for anonymisation) and **bulk** export (handing many anonymised — i.e.
masked — studies to an AI vendor at once, and correlating the batch of results
back to the right aliases).

This is primarily a **scaling + orchestration + packaging** problem on top of
solid per-study primitives — not a greenfield build.

## What the Codebase Already Gives Us

The masked-data → AI-vendor pipeline is built and proven, just one study at a time:

- **Ingest (import) today:** DICOM **C-STORE** into `dicom_scp` (port 11112)
  writes `originals/{org}/{study_uid}/{sop}.dcm` to MinIO and enqueues
  `anon_jobs`. The PACS simulator also does **ZIP/folder upload** and re-emits
  C-STORE (one association per study, made atomic in
  `docs/plans/2026-04-08-001-fix-atomic-batch-queue-zip-uploads-plan.md`).
- **Anonymise = the "masking":** `anon_engine` strips PHI to
  `anonymised/{org}/{alias_id}/…` and stores the reversible PHI mapping
  encrypted in the Secure Ledger.
- **Export to AI vendor today:** `forward_engine` pulls one study's anonymised
  files and pushes them to a vendor via **DICOMweb STOW-RS** or **C-STORE SCU**
  (`forward_engine/egress.py`). Vendor config lives in the `ai_destinations`
  table (`gateway/app/routers/destinations.py`): protocol, endpoint,
  AES-encrypted credentials, retry policy, `result_timeout_hours`,
  `return_method` (`webhook` / `dicom_cstore` / `poll` / `none`),
  `expected_result_format`.
- **Two safety nets already exist for export:** the **assurance gate**
  re-scans every file with `assess_phi_tags()` before it leaves (blocks the study
  if PHI is found), and **SSRF validation** on destination endpoints.
- **Result return:** `result_engine` ingests the vendor's response (SR) and
  re-identifies via the ledger.
- **Operator-facing download:** `GET /studies/{alias_id}/anonymised` already
  streams a per-study ZIP with `stream_zip` (no memory buffering).

### Hard new sub-problems

1. High-volume ingest without the per-study handshake overhead.
2. Handing a *batch* (not a single study) to the vendor.
3. **Correlating bulk results back** to the right aliases while guaranteeing
   only-clean (anonymised) data ever leaves the platform.

---

## Approaches

### Approach A — Protocol-native streaming (extend what's there)

Keep everything per-study but scale the fan-out. Bulk import = many parallel
C-STORE associations, or have the platform **pull** from the source PACS via
DICOM Query/Retrieve (C-MOVE/C-GET). Bulk export = batch-enqueue many
`forward_jobs`; the vendor receives via the STOW-RS / C-STORE receiver it already
runs.

**Advantages**
- Zero new formats or trust boundaries.
- Reuses assurance gate, retries, orphan recovery, audit — all per study, so
  failure granularity is excellent (one bad study ≠ failed batch).
- The vendor almost certainly already speaks DICOMweb / C-STORE.

**Drawbacks**
- Chatty — one association/handshake per study caps throughput.
- Requires **both sides online simultaneously** (network-coupled).
- No single auditable "package" for offline/contractual handoff.
- C-MOVE for pull-import adds Query/Retrieve SCP complexity the platform does not
  have yet.

**Best when:** Vendor runs a live endpoint, volumes are steady-state
(continuous trickle), and we want minimal new code.

### Approach B — Archive/package handoff (ZIP/TAR + manifest)

Bulk import: a new gateway endpoint (or watched MinIO "inbox" bucket) accepts
large ZIP/TAR uploads; a **bulk-ingest worker** unpacks, groups by
StudyInstanceUID, writes originals, enqueues anon. Bulk export: a
**bulk-export job** assembles many anonymised studies into one (chunked) ZIP/TAR
plus a **manifest** (`alias_id → files, checksums, study count`), lands it in
`processed/exports/`, and hands the vendor a **presigned URL** (or SFTP drop).
Vendor processes offline and returns a results batch keyed by the manifest.

**Advantages**
- Fully **decoupled in time** — vendor works on their own schedule, no live
  receiver needed.
- One auditable artifact with checksums = clean contractual/compliance story.
- Efficient at huge volume (no per-study handshakes); `stream_zip` already proves
  the streaming-assembly approach. Resumable downloads.

**Drawbacks**
- Artifacts can be GB–TB → storage + transfer cost; need chunking and a
  retention/lifecycle policy.
- Package security must be handled explicitly (encryption at rest, presigned-URL
  expiry, who can fetch).
- **Result correlation** must be built around the manifest.
- Coarser failure unit (a corrupt package hurts the whole batch); less real-time
  per-study feedback until the package is built.

**Best when:** Vendor prefers/contracts for batch handoff, or can't run an
inbound endpoint; auditors want a tangible artifact.

### Approach C — Shared object-storage / cross-account bucket

Treat storage as the interface. Source drops DICOM into a dedicated **inbox
bucket/prefix**; ingest worker lists and pulls. For export, the platform writes
anonymised studies into a **vendor-readable bucket** (cross-account S3 IAM, or a
separate MinIO with scoped vendor creds); vendor reads directly and writes
results to a `results/` prefix the result_engine watches.

**Advantages**
- Massively scalable and cheap — no large payloads through the gateway, parallel
  reads, cloud-native.
- Natural fit since storage is already S3-compatible.
- Both sides fully decoupled; access scoped via IAM/presigned URLs.

**Drawbacks**
- Requires a bucket-sharing / IAM trust arrangement with the vendor (governance
  heavy).
- **Strong guarantee needed that only anonymised data ever lands there** —
  assurance gate must run *before* the write, and the bucket must be physically
  separate from `originals/`.
- Listing is eventually consistent; needs a completion marker per batch.
- Awkward for on-prem vendors with no cloud presence.

**Best when:** Vendor is cloud-native, volumes are very large, and we want the
lowest per-GB cost.

### Approach D — First-class "Batch" entity over A/B/C (orchestration layer)

Not an alternative transport — a **control plane** layered on whichever transport
we pick. Introduce a `batches` table: bulk import creates a batch, every study
tagged `batch_id`; bulk export operates on a batch (select N studies → fan out
`forward_jobs` *or* assemble a package), tracking per-study + aggregate state
(`X of N forwarded`, partial-failure retry, idempotent resume, result-back
reconciliation).

**Advantages**
- Operator visibility and governance (progress, partial retry, audit per study +
  per batch).
- Solves result-correlation cleanly (`batch_id` ↔ manifest ↔ `alias_id`).
- Fits the existing queue/worker/audit patterns exactly; makes any of A/B/C
  production-grade.

**Drawbacks**
- Most new surface area — DB schema, dashboard UI, new endpoints, reconciliation
  logic.
- Overkill if we only ever need a one-off export.

**Best when:** This is a recurring, audited, high-volume workflow (which the
per-study assurance/audit design suggests it is).

---

## Suggested Hybrid

The cleanest fit for this codebase is **D (Batch control plane) wrapping a
default transport of A, with B as the offline-handoff mode**:

- **Import:** add a bulk-ingest worker fed by either large ZIP uploads
  (B-style, reusing the proven extraction/atomic-grouping logic) or a watched
  inbox bucket (C-style) — both funnel into the existing `anon_jobs` pipeline, so
  anonymisation/assurance/audit are unchanged.
- **Export:** keep the per-study `forward_engine` path (A) as the streaming
  default since the assurance gate, retries, and result-return are already per
  study — and add a **package/manifest export mode** (B) for vendors who want a
  batch artifact. A `batches` entity ties it together and makes results
  reconcilable.

This reuses the assurance gate and Secure Ledger re-identification untouched,
which is exactly where the PHI-safety risk lives — so neither bulk mode weakens
the "only clean DICOM leaves" guarantee.

## Outstanding Questions

- **Does the AI vendor run a live receiver, or want an offline package?**
  (A/C vs B) — shapes the whole export design.
- **How do bulk results come back and get correlated?** Likely extend
  `return_method` to a batch-aware mode keyed by manifest / `batch_id`.
- Expected batch sizes (study count and total GB) — determines whether chunking
  and a retention/lifecycle policy are needed for package/bucket modes.
- On-prem vs cloud vendor presence — gates Approach C.

## Next Steps

→ `/ce:plan` for structured implementation planning once the vendor
  receiver/offline question and the result-correlation mechanism are decided.
