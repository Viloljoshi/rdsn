---
date: 2026-06-09
topic: edge-cli-bulk-anonymization
---

# Edge CLI + Edge Proxy Node for Bulk Anonymization

## Problem Frame

Today the only bulk client is the **3002 PACS Simulator GUI**, which C-STOREs *raw*
DICOM into the central platform and relies on the **server-side** `anon_engine` to
de-identify. That has two limits for real client deployments:

1. **No automation surface** — bulk/scripted ingestion of large study sets requires
   clicking through a GUI.
2. **Raw PHI leaves the secure network** — sending un-anonymized DICOM to a central
   platform is a non-starter for hospitals with strict data-residency / HIPAA / DPDP
   posture.

The ask: a client can run **one command on their own server** to install a
**long-running edge node** inside their secure network, then use a **CLI** to bulk
ingest and anonymize studies. PHI is de-identified and vaulted **at the edge**; only
de-identified data ever crosses to the central platform. This is a separate surface
from (and parallel to) the 3002 GUI.

## Target Data Flow (agreed)

```
Client secure network                          Central platform / cloud
┌────────────────────────────────────┐
│ folder of .dcm ─► EDGE NODE         │
│                    • anonymize      │   de-identified study
│                    • vault PHI ◄─────────────────┐ (PHI never crosses)
│                    • forward ───────┼──────────►  route → AI vendor
│                                     │                       │ result (de-id)
│  re-identify (local vault) ◄────────┼── poll ◄──────────────┘
│        │                            │
│        ▼ local PACS                 │
└────────────────────────────────────┘
```

## Requirements

- **R1. One-command install.** A client admin runs a single documented command on
  their own server to install and start the edge node (long-running service) plus the
  CLI, with no manual config-file editing required to get running.
- **R2. Enrollment with central.** Installation enrolls the edge with the central
  platform using an install/enrollment token. After enrolment the edge authenticates
  to central and pulls its operating config (routing rules, anonymisation profiles,
  destinations) rather than holding them statically.
- **R3. Recursive folder bulk ingest (v1 ingest mode).** `radiantshield ingest <dir>
  --recursive` walks a directory tree, groups files into studies, and processes them
  in bulk with visible progress (files/studies scanned, % complete, per-study result).
- **R4. Edge-side anonymisation.** De-identification happens locally at the edge using
  the same PS3.15 profile logic as the platform. Raw PHI never leaves the secure
  network — only de-identified payloads are transmitted to central.
- **R5. Local PHI vault.** The PHI↔alias vault is stored encrypted **at the edge**
  under a per-org key held at the edge. Central stores only de-identified data and
  alias references; it never receives PHI.
- **R6. Forward de-identified studies to central.** The edge transmits only
  de-identified studies to central, which evaluates routing rules and dispatches to AI
  vendors. (Reuses the platform's existing egress; central is the AI router.)
- **R7. Outbound-only networking.** The edge initiates **all** connections. It does not
  require any inbound openings into the secure network — in particular it **polls**
  central for AI results rather than central pushing to it.
- **R8. Edge-side re-identification & local delivery.** When a de-identified AI result
  becomes available, the edge pulls it, re-identifies it using the **local** vault, and
  delivers the re-identified result to a configured local PACS (or local output).
- **R9. CLI operational surface.** Beyond `ingest`, the CLI exposes lifecycle and
  observability verbs: install/enroll, start/stop, `status`, `logs`, and bulk-job
  progress. Exact verb names settled in planning.
- **R10. Bulk safety & idempotency.** Re-running an ingest does not double-process
  already-handled studies; failures are individually retriable; a long bulk run can be
  interrupted and resumed without corrupting state or the vault.
- **R11. Audit continuity.** The edge keeps a local audit log and emits de-identified
  audit/status events to central so the lifecycle remains observable centrally without
  exposing PHI.
- **R12. Central accepts pre-anonymised edge studies.** Central must ingest studies
  that are *already* de-identified by an enrolled edge **without re-anonymising them**,
  track their alias for routing, and make returning AI results retrievable by the
  originating edge — all without holding any PHI.

## Success Criteria

- A client admin installs **and** enrols the edge node with a single command + token,
  with no hand-editing of config, and `radiantshield status` reports healthy.
- One `ingest` command against a folder of N studies anonymises and forwards all N,
  and a network capture shows **only de-identified** payloads leaving the secure
  network (no PHI on the wire to central).
- AI results for edge-originated studies are re-identified **at the edge** and delivered
  to the local PACS; central is verifiably PHI-free for these studies.
- A large folder (thousands of files) processes unattended via a single command; an
  interrupted run resumes without reprocessing completed studies.

## Scope Boundaries

- **v1 ingest = recursive folder only.** C-STORE proxy listener, ZIP-archive ingest, and
  watch-folder auto-ingest are explicitly **deferred** to later versions (the node is
  still architected so a proxy listener can be added without rework).
- **Edge anonymises; central routes.** v1 does not move AI-vendor routing to the edge
  (that was the rejected "edge routes to AI directly" option) and does not build a
  standalone/air-gapped mode (central enrolment is required).
- **3002 GUI unchanged.** The CLI/edge is a separate, parallel surface; no changes to the
  PACS Simulator GUI.
- **Single edge per client for v1.** Fleet management of many edge nodes from one central
  console is out of scope, though enrolment should not preclude it later.
- **No key escrow / central key recovery in v1** (see Key Decisions).

## Key Decisions

- **Anonymise at the edge, vault at the edge** — chosen over central anonymisation so raw
  PHI never crosses the secure-network boundary (the core compliance value).
- **Long-running edge node + CLI** (not a one-shot binary, not a generic container bundle)
  — a managed service the CLI installs, drives, and observes.
- **Central is the AI router; edge feeds it de-identified studies and polls for results**
  — keeps AI-vendor relationships and routing config centralised while keeping PHI local.
- **Outbound-only edge** — no inbound network holes; results are pulled, not pushed.
- **Edge-held encryption key, no escrow in v1** — follows directly from "PHI never leaves
  the edge"; the per-org key is client-controlled. Key recovery/escrow is a deferred,
  separately-decided feature.

## Dependencies / Assumptions

- **Central-side change is required (R12):** an enrolment/identity mechanism, an endpoint
  to accept already-de-identified edge studies (flagged so the server does not
  re-anonymise), and a result-retrieval (poll) endpoint scoped to the originating edge.
- **Reuse of existing logic at the edge:** `anonymise.py`, `validation.py` (PS3.15
  checker), `crypto.py` (AES-256-GCM vault), and the re-identify logic are assumed
  reusable as the edge runtime's core rather than reimplemented.
- Assumes the client server is Linux with outbound HTTPS to central.

## Outstanding Questions

### Resolve Before Planning
- (none — core product decisions resolved)

### Deferred to Planning
- [Affects R1][Technical] Packaging/distribution of the edge node + CLI: single static
  binary embedding the daemon, vs. an installer that registers a systemd service, vs. a
  small container the installer pulls. (Form factor "long-running node" is fixed; the
  packaging mechanism is a planning/codebase decision.)
- [Affects R2][Technical] Edge identity & enrolment auth: signed install token → issued
  edge credential (API key vs. mTLS), token lifetime, and revocation.
- [Affects R7][Technical] Result-poll mechanism: cadence, long-poll vs. interval,
  correlation of returned de-identified results to edge-held vault entries.
- [Affects R12][Needs research] Central ingest path for pre-anonymised studies: how the
  existing pipeline must branch to skip anonymisation, register the alias without PHI,
  and expose results for edge polling.
- [Affects R4/R5][Technical] How much of the existing services to extract into a shared
  "edge runtime" library vs. run as trimmed containers, given the single-command-install
  and small-footprint goals.
- [Affects R3/R10][Technical] Bulk-run state store at the edge (resume/idempotency) and
  how study grouping/dedup is tracked across re-runs.

## Next Steps
→ `/ce:plan` for structured implementation planning
