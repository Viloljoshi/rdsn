---
title: "feat: Edge PACS Push Ingest (C-STORE SCP auto-receiver)"
type: feat
status: active
date: 2026-06-10
deepened: 2026-06-10
origin: docs/brainstorms/2026-06-10-edge-pacs-push-ingest-requirements.md
---

# feat: Edge PACS Push Ingest (C-STORE SCP auto-receiver)

## Overview

Add a DICOM **C-STORE SCP listener** to the `edge_agent` daemon so the edge ingests
studies **pushed** by a hospital PACS — no local files. New studies a modality/PACS
auto-forwards to the edge's AE land in real time and flow through the **existing** edge
pipeline (anonymise locally → vault PHI → forward de-identified → poll results →
re-identify → deliver). This is purely a new *source* feeding the pipeline; it un-defers
the "C-STORE proxy listener" left out of the edge plan (`2026-06-09-001`).

## Problem Frame

The admin running the edge CLI is connected to a hospital PACS and has no DICOM on local
disk, so folder ingest (`radiantshield ingest <folder>`) doesn't fit. The edge needs to
receive studies over the DICOM network, automatically as modalities produce them.
(see origin: docs/brainstorms/2026-06-10-edge-pacs-push-ingest-requirements.md)

## Requirements Trace

- **R1.** C-STORE SCP auto-receiver in the edge daemon (configurable AE title + port).
- **R2.** Accept C-STORE only from an allowlist of calling AE titles (reject + log others);
  answer C-ECHO for any caller (connectivity test).
- **R3.** Process a study after a configurable quiescence interval following the last
  received instance / association release (reuse the completion-timer pattern).
- **R4.** Received studies feed the same edge state machine + anonymise path as folder
  ingest, de-duped by study (re-sent studies not reprocessed).
- **R5.** Folder ingest and standalone `anonymize` remain available; the SCP is additive.
- **R6.** `radiantshield status` reflects SCP-received studies; rejected/unknown-AE
  attempts are logged.
- **R7.** SCP AE title, listen port, and allowed calling AE titles are configurable.

## Scope Boundaries

- **Push (C-STORE SCP) only.** Pull / Query-Retrieve (C-FIND/C-MOVE) is out of scope — the
  edge receives **new** studies going forward, not historical backfill (see origin).
- **No filesystem/DB access to the PACS** — DICOM networking only.
- **No new anonymise/forward/result logic** — reuse the edge pipeline unchanged.
- **No DICOM-TLS in v1** (see Key Decisions + Risks) — but the v1 security boundary is
  **interface-bind + source-IP firewall ACL to the PACS** (mandated), with the AE allowlist
  as defense-in-depth/audit. Encrypted inbound (DICOM-TLS) is a documented follow-up.
- **The AI-result inbound branch is NOT ported** — the edge already pulls results via the
  `ResultPoller`; this SCP handles the patient-ingest path only.

## Context & Research

### Relevant Code and Patterns

- **Reference SCP (mirror, don't import):** `services/dicom_scp/dicom_scp/main.py` —
  `_TRANSFER_SYNTAXES` + `_ALL_STORAGE_CONTEXTS` (rebuilds every Storage SOP class with
  compressed syntaxes; `AllStoragePresentationContexts` is uncompressed-only), `AE` +
  `add_supported_context(Verification)`, `EVT_C_ECHO → lambda event: 0x0000`,
  `ae.start_server((host,port), block=False)` → `ThreadedAssociationServer` (thread per
  association), `scp.shutdown()`, and the `_run_timer_loop` quiescence sweep using
  `stop_event.wait(timeout=...)`. `dicom_scp/handler.py` — `_DICOM_UID_RE = ^[0-9.]{1,64}$`,
  `event.encoded_dataset()` bytes + size guard, Modality/BodyPart `_get_tag`, per-association
  registry (`defaultdict(set)` + `registry_lock`), `EVT_RELEASED` pop+flush.
- **Coupling to sever:** the central `handle_store` writes to MinIO, upserts Postgres
  `studies`, and `rpush(ANON_JOBS)` — none of which exist on the edge. The store-handler
  factory closes over those clients; there is **no reusable receiver class**. → The edge
  reimplements a slim SCP and substitutes an edge sink.
- **Edge join point:** `services/edge_agent/edge_agent/ingest.py` `Ingestor._process_study`
  is the per-study core (register_study → CAS claim → `anonymise` → vault → **mandatory
  strict `assess_phi_tags` gate** → stage → ANONYMISED), but it reads bytes **from disk
  paths**. `services/edge_agent/edge_agent/state.py` `register_study` (idempotent, allocates
  aliases once; `study_key` is a keyed HMAC of the real UID) + `transition` (CAS) is the
  de-dup/idempotency mechanism (R4).
- **Daemon wiring:** `services/edge_agent/edge_agent/main.py` `build_components()` +
  `run()` (shared `threading.Event`, `_loop` periodic threads, Unix control socket). Edge
  uses SQLite with a **fresh connection per call** (`state.py` `_connect`, WAL +
  busy_timeout) — already safe for new SCP threads **provided no connection is shared**.
- **SCP-in-host-process precedent:** `services/pacs_simulator/app/scp.py` runs
  `start_server(block=False)` inside a non-DICOM process, **env-gated** (`PACS_SCP_AUTOSTART`)
  so tests don't bind a port — mirror this for test-friendliness.

### Institutional Learnings

- `docs/plans/2026-04-02-001-feat-study-level-processing-plan.md` — origin of the
  completion-timer design: `id(event.assoc)` stable for the association; EVT_ABORTED must
  also flush (files before an abort are valid); timer uses `wait(timeout)` not `sleep`.
- `docs/solutions/test-failures/uv-workspace-pytest-fastapi-asgi-lifespan-2026-03-31.md` —
  per-member `conftest.py` `sys.path` insert; test SCP handlers with a MagicMock `event` +
  injected deps (like `dicom_scp/tests/test_handler.py`) rather than binding a real port.
- **`pydicom.config.convert_wrong_length_to_UN = True`** must be set at module import in
  every process that calls `dcmread` (tolerates vendor-malformed private tags) — the new
  SCP module must set it.

### Greenfield (no prior art — flagged)

- **Calling-AE allowlist + rejected-AE logging (R2/R6)** — no allowlist anywhere today
  (`dicom_scp/main.py` explicitly: "no AE Title allowlist — any PACS can C-STORE").
- **DICOM-TLS (R1)** — none on any path in the platform.

### External References

- None. pynetdicom is well-established in-repo; the one nuance (`require_calling_aet` vs
  C-ECHO) is resolved below. External research skipped.

## Key Technical Decisions

- **Allowlist via an in-handler check, not `require_calling_aet`.** `ae.require_calling_aet`
  rejects the *whole association* — including C-ECHO — which would break "answer C-ECHO from
  anyone." So the association stays open (Verification succeeds for all), and the
  `EVT_C_STORE` handler reads `event.assoc.requestor.ae_title`, compares to
  `allowed_calling_aes`, and returns a refused C-STORE status + logs the rejection when not
  allowed. Decode/strip the AE title exactly as the central handler does
  (`handler.py:313-318`) so a trailing-space/encoding mismatch can't silently reject a
  legitimate AE — pin the comparison semantics.
- **[Deepened — REVERSED] Durable per-study accumulation, not in-memory.** The original
  in-memory `{uid: blobs}` + quiescence-timer design has a **silent patient-data-loss path**:
  a study split across associations (slow/paused modality, network stall, large study) whose
  gap exceeds the idle threshold flushes **incomplete**, is anonymised+forwarded as if whole,
  and its late instances then re-accumulate but are **silently dropped** because
  `register_study` finds the study already past PENDING (`_DONE_OR_BEYOND` skip). It also has
  no memory bound (OOM-kills the whole daemon). Adopt the **central pattern**: each accepted
  instance is written to a local **incoming staging dir keyed by StudyInstanceUID**, and a
  **received-study tracking record** (`study_uid`, `last_received_at`, `instance_count`) is
  upserted on every instance so the **idle clock resets per instance across all
  associations**. A study is claimed for processing via a **CAS transition** (the conditional
  `UPDATE ... WHERE status='receiving'` rowcount==1 guard, central's proven primitive — this
  is the double-flush guard, not the downstream dedup) only after it's genuinely idle past
  the threshold (or EVT_RELEASED + idle). On the edge this is cheap local-disk + SQLite-WAL
  writes, not a network round-trip. This single change resolves the premature-flush bug,
  the OOM risk (disk is the buffer, memory is bounded), and the shutdown-drain question.
- **Loud late-arrival handling.** Even with durable accumulation, instances that arrive after
  a genuine long gap (post-flush) must **not** be silently dropped: log + count a
  `late_after_flush` event surfaced in `status`. (Re-forwarding late instances as a
  supplement to an already-forwarded study is deferred — needs a central "add instances to
  existing alias" path — but the drop must be visible, never silent.)
- **Converge via a new `Ingestor.ingest_study_bytes(study_uid, blobs, meta)`.** Refactor the
  per-study body out of `_process_study` so it takes byte blobs (read from the incoming
  staging dir at claim time); folder ingest reads paths→bytes→calls it too. Both sources
  share one pipeline; downstream untouched (R4, R5). `meta` is captured **first-instance-wins**
  (mirror central first-file-wins); treat `file_count` as advisory under partial flush.
- **Reimplement a slim SCP in `edge_agent/scp.py`** (copy the pure parts) rather than import
  `dicom_scp` (which drags MinIO/Redis/psycopg2). A future `shared.scp_receiver` extraction
  is possible but out of scope.
- **[Deepened — security] The trust boundary is the network, not the allowlist.** Calling AE
  titles are cleartext, operator-chosen, and trivially spoofable on an open port — the
  allowlist is a **misconfiguration guard + audit label, not authentication**. Therefore:
  (a) `scp_bind_host` does **not** default to `0.0.0.0`; the settings validator **rejects
  enabling the SCP without an explicit bind host** (bind to the specific interface facing the
  PACS); (b) the runbook **mandates a host firewall / source-IP ACL** restricting the port to
  the known PACS IP(s) — this is the real control and is cheaper than TLS. The allowlist
  stays (fail-closed) as defense-in-depth.
- **Fail-closed allowlist:** empty `allowed_calling_aes` ⇒ reject all C-STORE. Settings
  validator refuses to enable the SCP with an empty allowlist.
- **[Deepened] Resource caps + backpressure.** `_pending`/staging is bounded:
  `ae.maximum_associations` + an accept rate-limit (C-ECHO is open to anyone → an
  unauthenticated caller could exhaust threads/FDs with association floops); a max
  pending-studies and max total-staged-bytes ceiling that refuses new C-STORE with `0xA700`
  (Out of Resources — the DICOM-correct backpressure); a **max-buffer-age** force-flush/evict
  so a never-idle or abandoned study can't pin resources; a lowered per-instance size default
  (500 MB is too high for the buffer) **and** a guard on **decoded/decompressed** size
  (compressed transfer syntaxes → decompression-bomb risk; the byte cap is on encoded bytes).
- **Rejection logging is rate-limited + sanitized.** Per-source/per-AE counters flushed
  periodically (not one line per rejected instance → log-flood DoS); the logged calling-AE
  string is length-bounded + control-chars stripped (untrusted input → log-injection guard).
- **SCP port default 11115** to avoid colliding with the outbound `local_pacs_port` (11112).
- **No DICOM-TLS in v1** — documented residual risk (see Risks). v1 posture = interface-bind
  + source-IP ACL + allowlist; encrypted inbound is a follow-up.

## Open Questions

### Resolved During Planning

- Allowlist mechanism → in-handler check (above).
- Study-completion model → **[deepened — reversed]** durable per-study staging dir +
  per-instance idle-clock reset + CAS claim (central's pattern), **not** an in-memory
  accumulator. Fixes the silent incomplete-study flush + OOM (above).
- Where the receiver lives → new slim `edge_agent/scp.py`, not a `dicom_scp` import.
- Transfer syntaxes → mirror `dicom_scp`'s `_ALL_STORAGE_CONTEXTS` (compressed + uncompressed).
- TLS → deferred to a follow-up; v1 ships without it. **[deepened]** v1's real boundary is
  interface-bind + source-IP firewall ACL (mandated), allowlist as defense-in-depth.
- Trust boundary → **[deepened]** network ACL, not the AE allowlist; `scp_bind_host` has no
  `0.0.0.0` default and the validator rejects enabling the SCP without an explicit bind host.

### Deferred to Implementation

- Exact refused C-STORE status code for a disallowed AE vs. for resource-exhaustion
  backpressure (`0xA700` Out of Resources for the latter) and the precise idle-threshold,
  `max_buffer_age`, max-pending-studies, and max-total-staged-bytes defaults.
- Whether EVT_RELEASED should flush immediately or only mark the study eligible for the next
  sweep (latency vs. correctness for studies split across overlapping associations).
- How rejected-AE events and `late_after_flush` events surface beyond local logs (a local
  audit line vs. a counter in `status`).
- Graceful-shutdown details: `scp.shutdown()` placement + a SIGTERM handler (`run()` lacks
  both today) — with the durable staging model, in-flight bytes survive a crash, so shutdown
  drain is best-effort, not correctness-critical.
- Whether the incoming staging dir is a sibling of `staging_dir` or a dedicated
  `scp_incoming_dir` setting (keep PHI-bearing pre-anonymisation bytes clearly separated).

## High-Level Technical Design

> *This illustrates the intended approach and is directional guidance for review, not
> implementation specification. The implementing agent should treat it as context, not code
> to reproduce.*

```mermaid
sequenceDiagram
    participant PACS as Hospital PACS / modality
    participant SCP as edge_agent SCP (bound iface :11115)
    participant DISK as incoming dir {uid}/ + received-study row
    participant ING as Ingestor.ingest_study_bytes
    participant PIPE as state + vault + forward (existing)

    PACS->>SCP: C-ECHO (verify)
    SCP-->>PACS: 0x0000 (open to anyone)

    PACS->>SCP: C-STORE (instance) [calling AE]
    alt calling AE not in allowlist
        SCP-->>PACS: refused + counted rejection (rate-limited log)
    else over resource caps (pending/bytes)
        SCP-->>PACS: 0xA700 Out of Resources (backpressure)
    else allowed
        SCP->>SCP: validate UID + encoded & decoded size; extract Modality/BodyPart
        SCP->>DISK: write {uid}/{sop}.dcm; upsert last_received_at,instance_count
        SCP-->>PACS: 0x0000
    end
    PACS->>SCP: (more instances, maybe new association…) then RELEASE

    Note over SCP,DISK: sweep (every N s): CAS-claim studies idle > threshold (or RELEASE+idle),\nor force-evict past max_buffer_age. Idle clock reset per instance across associations.
    SCP->>ING: ingest_study_bytes(uid, blobs←read from {uid}/, meta)
    ING->>PIPE: register_study (dedup) → anonymise+vault → PHI gate → ANONYMISED
    Note over PIPE: forward + poll loops (unchanged) carry it to central & back
    Note over SCP,DISK: instance arriving AFTER a study's flush → log+count late_after_flush (never silent drop)
```

Invariant preserved: PHI is anonymised + vaulted locally before anything leaves; the real
StudyInstanceUID lives only in the local vault. The SCP only adds a source. **The incoming
dir holds un-anonymised PHI on local disk** — it must live under the edge's protected data
dir and be purged after a study is claimed + staged.

## Implementation Units

- [x] **Unit 1: Refactor `Ingestor` to expose a bytes-based per-study entry**

**Goal:** A single reusable per-study core both folder ingest and the SCP call.

**Requirements:** R4, R5

**Dependencies:** None.

**Files:**
- Modify: `services/edge_agent/edge_agent/ingest.py`
- Test: `services/edge_agent/tests/test_ingest.py`

**Approach:** Extract the body of `_process_study` into
`ingest_study_bytes(study_uid: str, blobs: list[bytes], meta: _StudyMeta) -> None` —
identical logic (register_study → CAS claim → per-blob `anonymise` + vault-once + strict
`assess_phi_tags` gate → stage → ANONYMISED) but iterating supplied `blobs` instead of
reading paths. `_process_study` becomes: read each path → bytes → build `_StudyMeta` →
call `ingest_study_bytes`. No behavior change for folder ingest.

**Execution note:** Keep the strict PHI gate exactly as-is — it must run on every blob path.

**Patterns to follow:** existing `_process_study` / `_meta` in `ingest.py`.

**Test scenarios:** existing folder-ingest tests still pass unchanged; a new direct
`ingest_study_bytes` call (2 in-memory blobs, one study) lands at ANONYMISED with PHI
vaulted and de-identified files staged; the PHI gate still fails a study whose blobs retain
PHI.

**Verification:** `uv run pytest services/edge_agent/tests/test_ingest.py` passes; folder
and bytes paths share one code path.

- [x] **Unit 2: SCP settings + validation**

**Goal:** Configurable, fail-closed SCP settings on `EdgeSettings`.

**Requirements:** R1, R2, R7

**Dependencies:** None.

**Files:**
- Modify: `services/edge_agent/edge_agent/settings.py`
- Modify: `.env.example`
- Test: `services/edge_agent/tests/test_settings.py` (new)

**Approach:** Add a "DICOM C-STORE SCP (inbound)" group: `scp_enabled: bool = False`,
`scp_ae_title: str = "RADIANTSHIELD"`, **`scp_bind_host: str = ""`** (no `0.0.0.0` default —
operator must set the interface facing the PACS), `scp_port: int = 11115`,
`allowed_calling_aes: list[str] = []`, `scp_idle_threshold_seconds: int = 30`,
`scp_timer_interval_seconds: int = 10`, plus resource caps:
`scp_max_file_mb: int = 100` (lowered from 500 — it's a buffer, not durable storage; +
a `scp_max_file_bytes` property on **encoded** bytes), `scp_max_decoded_file_mb: int`
(decompression-bomb guard on the **decoded** dataset), `scp_max_pending_studies: int`,
`scp_max_staged_mb: int` (total incoming-dir ceiling → `0xA700` backpressure),
`scp_max_buffer_age_seconds: int` (force-evict abandoned/never-idle studies),
`scp_maximum_associations: int = 10` (passed to `ae.maximum_associations`),
`scp_incoming_dir: str` (PHI-bearing pre-anonymisation bytes, kept separate from
`staging_dir`). Add a `model_validator` that: **rejects** `scp_enabled and not scp_bind_host`
(the trust boundary is the bind+ACL — see Key Decisions); **rejects** `scp_enabled and not
allowed_calling_aes` (fail-closed); validates `scp_ae_title` (≤16 chars, ASCII). Accept
`allowed_calling_aes` from env as JSON **or** comma-separated (add a `field_validator`),
since operators will set a plain list.

**Patterns to follow:** the existing `EdgeSettings` validator + the `local_pacs_*` block.

**Test scenarios:** comma-separated and JSON env both parse to a list; `scp_enabled=True`
with empty allowlist fails validation; `scp_enabled=True` with empty `scp_bind_host` fails
validation; an over-long AE title fails; defaults are sane (disabled, port 11115, no bind
host, 100 MB encoded cap).

**Verification:** `uv run pytest services/edge_agent/tests/test_settings.py` passes.

- [x] **Unit 3: The edge C-STORE SCP receiver (`edge_agent/scp.py`)**

**Goal:** A slim pynetdicom SCP that accepts allowlisted C-STORE, answers C-ECHO for all,
**durably stages** instances per study to disk with a per-instance idle clock, and
CAS-claims idle studies into the pipeline.

**Requirements:** R1, R2, R3, R4, R6

**Dependencies:** Units 1, 2.

**Files:**
- Create: `services/edge_agent/edge_agent/scp.py`
- Modify: `services/edge_agent/edge_agent/state.py` (received-study tracking table + CAS claim)
- Test: `services/edge_agent/tests/test_scp.py`

**Approach:** Set `pydicom.config.convert_wrong_length_to_UN = True` at import. Build the AE
mirroring `dicom_scp/main.py`: `_ALL_STORAGE_CONTEXTS` (compressed + uncompressed),
`add_supported_context(Verification)`, `ae.maximum_associations = scp_maximum_associations`,
handlers `{EVT_C_STORE: store, EVT_C_ECHO: ack-0x0000, EVT_RELEASED: release, EVT_ABORTED:
abort}`. The `store` handler:
1. read `event.assoc.requestor.ae_title`; **decode/strip it the same way as central
   `handler.py:313-318`**; if not in `allowed_calling_aes` → **count** the rejection (per-AE
   counter, rate-limited log; the logged AE string length-bounded + control-chars stripped)
   and return a refused status (no bytes processed);
2. enforce resource caps **before** writing: if pending-studies or total-staged-bytes over
   the ceiling → return `0xA700` Out of Resources (backpressure);
3. extract bytes via `event.encoded_dataset()`; enforce `scp_max_file_bytes` on encoded
   bytes; decode and enforce `scp_max_decoded_file_mb` (decompression-bomb guard);
4. validate StudyInstanceUID with `_DICOM_UID_RE` (copy verbatim); extract Modality/BodyPart;
5. **write the instance to `scp_incoming_dir/{study_uid}/{sop_uid}.dcm`** and **upsert a
   received-study tracking row** (`study_uid`, `last_received_at=now`, `instance_count+1`,
   `total_bytes+=`, `status='receiving'`) — this resets the idle clock per instance **across
   all associations**; return `0x0000`.
A `sweep()` method (driven by the daemon timer, Unit 4): for each `receiving` study idle past
`scp_idle_threshold_seconds` (or whose association released + idle), **or** any study older
than `scp_max_buffer_age_seconds`, **CAS-claim** it (`UPDATE ... SET status='claimed' WHERE
study_uid=? AND status='receiving'`; proceed only if rowcount==1 — the double-flush guard),
read the study's blobs from `scp_incoming_dir/{uid}/`, call `ingestor.ingest_study_bytes`,
then **purge the incoming dir** for that uid on success. The `release` handler marks that
association's studies release-eligible (defer immediate-vs-next-sweep to impl). A C-STORE for
a study already past `receiving` (flushed) → write nothing, **log + count `late_after_flush`**
(never a silent drop). Expose `start(stop_event)` returning the `ThreadedAssociationServer`
handle and a `shutdown()`. Env-gate actual binding so unit tests don't open a port (mirror
`pacs_simulator/app/scp.py`).

**Execution note:** Test-first at the handler level — assert allowlist accept/reject and the
CAS claim (single-winner under concurrent sweeps) before wiring the real socket.

**Technical design:** *(directional)* Received-study tracking lives in the SQLite state DB
(WAL, fresh connection per call — never share a connection across pynetdicom threads). The CAS
claim is central's proven primitive (`UPDATE ... WHERE status=? → rowcount==1`), here the
guard against two sweeps / a sweep + a release double-claiming one study. The incoming dir is
the buffer (memory stays bounded; a crash leaves staged bytes that orphan-recovery re-claims,
and the PACS can also re-push). Downstream dedup is unchanged: `register_study` finds a
re-pushed already-processed study's row past PENDING and the Ingestor skips it.

**Patterns to follow:** `dicom_scp/main.py` AE/contexts/handlers + `last_file_received_at`
idle-clock reset; `dicom_scp/handler.py` UID regex + size guard + AE decode/strip
(313-318) + tag extraction; `state.py` `transition` CAS + WAL per-call connection;
`pacs_simulator/app/scp.py` env-gated bind.

**Test scenarios:** C-STORE from an allowlisted AE stages bytes to the incoming dir + upserts
the tracking row; sweep CAS-claims an idle study and calls `ingest_study_bytes` with the
right blobs then purges the dir; C-STORE from a non-allowlisted AE is rejected (refused
status) + counted, nothing staged, `ingest_study_bytes` NOT called; AE-title trailing-space
variant still matches the allowlist (decode/strip parity); C-ECHO returns 0x0000 regardless
of caller; an adversarial StudyInstanceUID is rejected by the regex (and cannot escape the
incoming dir — path-safety); a study split across **two associations** with a gap < threshold
flushes as **one** complete study (idle clock reset proves it); two concurrent `sweep()` calls
claim a study exactly once (CAS); a re-pushed already-processed study does not double-process;
a late instance after flush is counted as `late_after_flush`, not dropped silently; oversized
encoded **and** oversized decoded instances are refused; over-cap pending/bytes returns
`0xA700`; a study past `max_buffer_age` is force-evicted.

**Verification:** `uv run pytest services/edge_agent/tests/test_scp.py` passes (handler-level,
no real port).

- [x] **Unit 4: Wire the SCP into the daemon lifecycle**

**Goal:** The daemon starts/stops the SCP (gated on `scp_enabled`), runs its quiescence
sweep, and shuts it down cleanly.

**Requirements:** R1, R3, R5, R6

**Dependencies:** Unit 3.

**Files:**
- Modify: `services/edge_agent/edge_agent/main.py`
- Test: `services/edge_agent/tests/test_main.py`

**Approach:** In `build_components`, when `scp_enabled`, construct the SCP receiver with the
shared `components.ingestor`; add it to the `Components` dataclass. **Emit a loud startup log
line** stating the SCP is listening unencrypted on `{bind_host}:{port}` and that a source-IP
firewall ACL to the PACS is required (no-TLS sign-off gate). In `run()`: if enabled,
`start()` the SCP (hold the server handle) and start one daemon thread for the quiescence
sweep via the existing `_loop(scp.sweep, scp_timer_interval_seconds, stop, "scp-sweep")`.
Add a `try/finally` so `scp.shutdown()` runs on stop, and register `SIGTERM → stop.set()`
(both absent today). **Orphan recovery for the SCP:** on startup, a study left in `receiving`
(or `claimed` but not yet ANONYMISED) with bytes in `scp_incoming_dir` from a prior crash must
be re-made claimable by the sweep (reset `claimed`→`receiving`, mirroring the existing
`recover_orphans()` re-queue of `*_processing`) — extend `recover_orphans()` rather than add a
parallel path. `status` already reflects studies in the state DB, so SCP-received studies
appear there (R6) — also surface rejected-AE and `late_after_flush` counts.

**Test scenarios:** `build_components` wires the SCP only when `scp_enabled`; with it
disabled the daemon behaves exactly as before (regression); an integration test that binds
an ephemeral port, sends one study via a local pynetdicom C-STORE SCU from an allowlisted AE,
and asserts the study reaches ANONYMISED in the edge state (gate this test so it's skippable
if port binding is unavailable in CI).

**Verification:** `uv run pytest services/edge_agent/tests/test_main.py` passes; daemon
starts/stops the SCP without leaking the port.

- [x] **Unit 5: Docs + config**

**Goal:** Operators know how to point a PACS at the edge and verify it.

**Requirements:** R1, R2, R7

**Dependencies:** Units 2–4.

**Files:**
- Modify: `docs/edge/README.md`, `docs/edge/LOCAL_DEMO.md`, `docs/PROJECT_OVERVIEW.md`,
  `.env.example`
- Test: n/a (docs) — include a manual verification recipe.

**Approach:** Document enabling the SCP (`SCP_ENABLED`, `SCP_AE_TITLE`, `SCP_PORT`,
`ALLOWED_CALLING_AES`), the deployment step (hospital adds the edge as a C-STORE destination
+ does a C-ECHO test), the allowlist requirement, the no-TLS v1 caveat, and how to verify
locally by C-STORE-ing to the edge (e.g. from the pacs_simulator or `storescu`). Add the
edge SCP listener to the PROJECT_OVERVIEW service map note.

**Verification:** A reader can enable the SCP, send a study, and see it reach `delivered`.

## System-Wide Impact

- **Interaction graph:** New inbound DICOM listener inside the edge daemon; new daemon thread
  (sweep) + per-association threads (pynetdicom); a new received-study tracking table in the
  state DB + a new PHI-bearing incoming staging dir. `Ingestor` gains a bytes entry; folder
  ingest re-routes through it. forward/poll loops, central, and `dicom_scp` are unchanged.
- **Error propagation:** A refused/oversized/invalid/over-cap C-STORE returns a DICOM failure
  status (`0xA700` for resource exhaustion) to the PACS and is counted/logged; it must not
  crash the listener or the daemon. A flush failure marks the study failed (Ingestor's
  existing handling) and leaves its incoming bytes for orphan recovery rather than dropping
  the listener.
- **State lifecycle risks:** In-flight instances are **durable on disk** + tracked in the
  state DB — a crash does not lose them (orphan recovery re-claims; the PACS can also
  re-push). Per-instance idle-clock reset prevents the **incomplete-study premature-flush**
  bug (a study split across associations no longer flushes partial). Late-after-flush
  instances are logged+counted, never silently dropped. Dedup via `register_study` prevents
  double-processing on re-push; the **CAS claim** prevents two sweeps (or a sweep + a release)
  double-claiming one study.
- **Security / data-at-rest:** the incoming dir holds **un-anonymised PHI** on local disk
  before the pipeline runs — it must sit under the edge's protected data dir (not world-
  readable) and be purged once a study is claimed + staged. PHI is also briefly in RAM during
  decode/anonymise (unchanged from folder ingest). Inbound bytes have no in-transit integrity
  or encryption (no-TLS, see Risks).
- **Concurrency:** pynetdicom spawns a thread per association; all of them call `EdgeState`/
  `EdgeVault`, which open a fresh SQLite connection per call (WAL + busy_timeout) — safe as
  long as no connection is shared across threads. Do not cache a connection. The tracking-row
  upsert (store handler) and the CAS claim (sweep) both go through this per-call-connection
  pattern.
- **Resource exhaustion:** C-ECHO is open to anyone reachable on the port, so without the
  source-IP ACL an unauthenticated caller could flood associations/instances. Mitigated by
  `maximum_associations`, the pending-studies / total-staged-bytes ceilings (`0xA700`
  backpressure), `max_buffer_age` eviction, and rate-limited rejection logging — **but the
  firewall ACL is the primary control.**
- **Integration coverage:** Only the bind-a-port + local SCU integration test proves the real
  socket path; handler-level tests cover logic, the CAS claim, and the split-across-
  associations completeness case.

## Risks & Dependencies

- **The network ACL is the trust boundary, not the allowlist.** Calling AE titles are
  cleartext + spoofable; the open C-ECHO means anyone who can reach the port gets an open
  association. *Primary control:* bind to the specific interface facing the PACS (no
  `0.0.0.0` default; validator-enforced) **and** a host firewall / source-IP ACL restricting
  the port to the known PACS IP(s) — **mandated in the runbook and a deployment sign-off
  gate.** The AE allowlist is defense-in-depth + audit, fail-closed (empty ⇒ reject all,
  enforced in settings + handler).
- **No DICOM-TLS in v1 (PHI on the wire).** Inbound C-STORE is unencrypted; PHI traverses the
  intra-hospital network in clear. *Posture:* edge inside the secure network + interface-bind
  + source-IP ACL + allowlist; matches the platform's current TLS-free state. *Residual risk
  stated explicitly* — encrypted inbound (pynetdicom `ssl_context` on `start_server`) + cert
  management is a planned follow-up. **A loud startup log records the unencrypted bind**, and
  a hospital security review may require TLS before production — flag at deployment.
- **PHI at rest in the incoming dir.** Un-anonymised instances land on local disk before the
  pipeline runs. *Mitigation:* protected data dir (not world-readable), purge-on-claim, and
  orphan recovery rather than indefinite retention.
- **Resource exhaustion / DoS.** Without the ACL, the open C-ECHO + C-STORE surface is
  floodable (associations, instances, disk). *Mitigation:* `maximum_associations`,
  pending-studies + total-staged-bytes ceilings (`0xA700` backpressure), `max_buffer_age`
  eviction, encoded **and** decoded (decompression-bomb) size caps, and rate-limited +
  sanitized rejection logging (log-flood + log-injection guard).
- **Deployment dependency (push):** the hospital must add the edge as a C-STORE destination on
  their PACS/modality routing **and** open the source-IP ACL — requires PACS-admin + network/
  security access and possibly a security review.
- **Port reachability/binding:** the edge host must allow the chosen port from the PACS;
  privileged-port (<1024) concerns avoided by defaulting to 11115.
- **Latency = idle threshold:** a study isn't processed until it's been quiescent for the
  threshold (default ~30s), bounded by `max_buffer_age` — acceptable, documented.

## Documentation / Operational Notes

- Runbook updates (Unit 5): enabling the SCP, **setting `scp_bind_host` to the PACS-facing
  interface (no default)**, the **mandatory source-IP firewall ACL** to the PACS, the PACS-side
  destination config, C-ECHO verification, allowlist, the **no-TLS deployment sign-off gate**
  (loud startup log + security-review flag), the incoming-dir PHI-at-rest note (protected dir,
  purge-on-claim), the resource-cap knobs, and local verification via `storescu`/pacs_simulator.
- Operational signals: rejected-AE attempts (rate-limited, per-AE counts), `0xA700`
  backpressure events, and `late_after_flush` counts are logged for diagnosis;
  `radiantshield status` shows received studies progressing and surfaces these counters.
- Capacity: size the incoming-dir disk for `scp_max_pending_studies × max study size`; the
  `scp_max_staged_mb` ceiling protects the host disk.

## Alternative Approaches Considered

- **`ae.require_calling_aet` for the allowlist** — rejected: it rejects the whole association
  including C-ECHO, violating "answer C-ECHO from anyone." In-handler check chosen instead.
- **In-memory `{uid: blobs}` accumulator keyed off the quiescence timer** —
  **[deepened — rejected, was the original choice]** simpler and matched the bytes hand-off,
  but it has a **silent patient-data-loss path**: a study split across associations whose gap
  exceeds the idle threshold flushes incomplete → its late instances re-accumulate but
  `register_study` finds the study past PENDING and the Ingestor **silently drops** them. It
  also has no memory bound (OOM kills the daemon) and loses in-flight bytes on crash. Replaced
  by durable per-study staging + per-instance idle reset + CAS claim (central's proven
  pattern) — see Key Technical Decisions. The schema/per-instance-write cost the original
  rejected is exactly what buys correctness, and on the edge it's cheap local disk + SQLite,
  not a network round-trip.
- **The AE allowlist as the access-control boundary** — rejected as *sufficient*: AE titles
  are cleartext + spoofable and C-ECHO is open to all, so the allowlist can't be the security
  boundary. The network (interface-bind + source-IP ACL) is the boundary; the allowlist is
  defense-in-depth. See Key Technical Decisions + Risks.
- **Extract a shared `scp_receiver` used by both `dicom_scp` and the edge** — deferred: the
  central handler is coupled to MinIO/Postgres/Redis; a clean extraction is a larger refactor
  than this feature warrants.

## Sources & References

- **Origin document:** [docs/brainstorms/2026-06-10-edge-pacs-push-ingest-requirements.md](docs/brainstorms/2026-06-10-edge-pacs-push-ingest-requirements.md)
- Reference SCP: `services/dicom_scp/dicom_scp/main.py`, `services/dicom_scp/dicom_scp/handler.py`, `services/dicom_scp/dicom_scp/config.py`
- Edge pipeline: `services/edge_agent/edge_agent/{ingest,state,main,settings}.py`
- SCP-in-process precedent: `services/pacs_simulator/app/scp.py`
- Completion-timer design: `docs/plans/2026-04-02-001-feat-study-level-processing-plan.md`
- Prior edge plan: `docs/plans/2026-06-09-001-feat-edge-cli-bulk-anonymization-plan.md`
