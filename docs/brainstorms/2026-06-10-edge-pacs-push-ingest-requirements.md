---
date: 2026-06-10
topic: edge-pacs-push-ingest
---

# Edge PACS Push Ingest (C-STORE SCP auto-receiver)

## Problem Frame

The admin who runs the edge CLI is connected to a hospital **PACS** and does **not**
have DICOM files on local disk — the edge's current folder ingest (`radiantshield
ingest <folder>`) doesn't fit. The edge needs to source studies from the PACS over the
DICOM network, ideally **automatically** as new studies are produced by modalities, so
the admin doesn't manage files at all. Studies that arrive then flow through the existing
edge pipeline (anonymise locally → vault PHI → forward de-identified → poll results →
re-identify → deliver to local PACS) unchanged.

This un-defers the "edge proxy node / C-STORE proxy listener" that the edge plan
(`2026-06-09-001`) explicitly left out of v1.

## Requirements

- **R1. C-STORE SCP auto-receiver.** The edge daemon runs a DICOM C-STORE SCP listener
  (configurable AE title + port). The hospital configures its PACS/modalities to
  auto-forward new studies to that AE, so a study lands on the edge in real time as it is
  generated — no local files, no admin action per study.
- **R2. Access control (allowlist).** The listener accepts C-STORE **only** from an
  allowlist of configured calling AE titles (the hospital's PACS / modality AEs); any
  other caller's C-STORE is rejected and logged/audited. C-ECHO (verification) is answered
  for **any** caller so PACS admins can test connectivity before/after routing is set up.
- **R3. Study-complete trigger.** A received study is processed once it is "complete" —
  after a configurable quiescence interval following its last received instance /
  association release (reusing the platform's existing completion-timer pattern) — then it
  automatically enters the edge pipeline. This handles studies split across multiple
  associations without needing an explicit "done" signal from the PACS.
- **R4. Same pipeline + de-dup.** Received studies feed the **same** edge pipeline and
  durable state machine as folder ingest (anonymise → vault → forward → poll →
  re-identify → deliver). A study already processed (same StudyInstanceUID) is **not**
  reprocessed if the PACS re-sends it.
- **R5. Folder ingest remains.** `radiantshield ingest <folder>` and the standalone
  `anonymize` command stay available for manual/offline use; the SCP receiver is additive,
  not a replacement.
- **R6. Operator visibility.** `radiantshield status` reflects studies received via the
  SCP as they move through the pipeline; rejected/unknown-AE attempts are logged so the
  admin can see and diagnose them.
- **R7. Configuration.** The SCP AE title, listen port, and allowed calling AE titles are
  set via edge configuration. The hospital points its PACS/modality routing at the edge's
  AE + host + port.

## Success Criteria

- With the hospital PACS configured to forward to the edge's AE, a newly generated study
  auto-arrives, is anonymised + vaulted locally, and forwarded de-identified to central —
  with no admin action and no file on local disk.
- A C-STORE from an un-allowlisted AE is rejected and logged; a C-ECHO from the PACS
  succeeds (so connectivity can be verified independently of routing).
- A study the PACS re-sends is not double-processed (idempotent).
- `radiantshield status` shows SCP-received studies progressing to `forwarded` /
  `delivered`.

## Scope Boundaries

- **Push (C-STORE SCP) only.** Pull / Query-Retrieve (C-FIND + C-MOVE/C-GET) is a
  **non-goal** this iteration. Consequence to accept: the edge receives **new** studies
  going forward; it cannot fetch **historical/backlog** studies, and the admin cannot
  self-serve a "fetch existing studies" — someone with PACS access must add the forwarding
  destination. (If backfill or admin-driven fetch turns out to be required, that's a
  separate pull/Q-R feature — see Outstanding Questions.)
- **No filesystem/DB access to the PACS.** The edge does not read DICOM off a PACS
  filesystem path or query its database directly — DICOM networking is the only interface.
- **No new anonymisation/forward/result logic.** Reuse the edge pipeline unchanged; this
  feature only adds a new *source* feeding it.
- **Single edge per site** (unchanged from the edge plan).

## Key Decisions

- **Push via C-STORE SCP, reusing the existing receiver** — user-chosen. Standard clinical
  auto-routing, real-time, and reuses the proven `dicom_scp` C-STORE handler rather than
  building net-new Query/Retrieve.
- **AE-title allowlist + open C-ECHO** — user-chosen. Appropriate posture for a PHI
  ingress point; C-ECHO stays open purely for connectivity testing (carries no PHI).
- **Study completion via a quiescence timer** (reuse the central pattern) — the
  pragmatic, PACS-agnostic way to know a multi-instance/multi-association study is done.

## Dependencies / Assumptions

- **Deployment dependency (push):** the hospital can add a routing/destination entry on
  their PACS (or configure modalities) to forward studies to the edge's AE + host + port.
  This typically requires a PACS administrator and may involve a security review of the
  new destination.
- The edge host's listen port is reachable from the PACS over the secure network.
- The edge daemon is already the long-running host process (from the edge plan); the SCP
  listener is an additional listener within it.

## Outstanding Questions

### Resolve Before Planning
- (none — core product decisions resolved)

### Deferred to Planning
- [Affects R3][Technical] Exact study-completion quiescence default and multi-association
  handling — reuse `dicom_scp/handler.py`'s completion-timer / `EVT_RELEASED` logic; pick
  the threshold.
- [Affects R1/R4][Technical] Where the receiver lives: extract the reusable parts of
  `dicom_scp/handler.py` (store handler, study grouping, completion timer) into a shared
  component vs. reimplement a slimmer SCP in `edge_agent`. The received bytes must converge
  on the same `register_study` + anonymise path the folder Ingestor uses.
- [Affects R1][Needs research] **DICOM-TLS on the inbound link.** Many hospitals require
  encrypted DICOM for PHI ingress; the platform currently has no DICOM-TLS on any path.
  Decide whether v1 must support TLS on the SCP or documents it as a follow-up/hardening.
- [Affects R2][Technical] How the calling-AE allowlist is matched (exact AE title; case),
  and how rejections are surfaced (audit event vs. local log).
- [Affects R1][Technical] Storage SOP classes / transfer syntaxes the SCP should accept
  (presentation-context negotiation) — mirror the set the platform's SCP already offers.

## Next Steps
→ `/ce:plan` for structured implementation planning
