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

## 2026-06-03 | Enterprise AI Routing — intelligent study routing with vendor selection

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
