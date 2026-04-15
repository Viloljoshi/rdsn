---
date: 2026-04-15
topic: pacs-sim-demo-reset-and-folder-upload
---

# PACS Simulator — Platform-Wide Demo Reset + Folder Upload as Primary Path

## Problem Frame

Two user-visible symptoms, one root cause each:

1. **"State not updating after send."** When the demo operator re-sends the same DICOM study, the pacs-sim worklist row appears (headers parsed, `files_received` increments) but all four checkpoints remain at `none` forever. Root cause: dicom-scp's at-most-once guard (`"Study ... already past 'receiving' — skipping enqueue"`) blocks re-processing because the StudyInstanceUID already reached a later state on a prior demo run. The current "Reset demo" button only clears the simulator's in-process worklist — it does **not** touch the platform DB, Redis queues, or MinIO. So every demo run after the first one is silent from the operator's perspective.

2. **"Can only send a single DICOM file, not a whole study."** The worklist shows `files_received: 1` because the operator used "Browse Files" to pick one `.dcm` file. "Browse Folder" exists but is styled as a secondary action, and the drop-zone copy doesn't foreground whole-study uploads. Operators are missing the folder path entirely.

Affects: anyone running the end-to-end pipeline demo against a live stack — the primary use case for pacs-sim today.

## Requirements

**Platform-Wide Demo Reset**
- R1. Pacs-sim's "Reset demo" button must clear platform state in addition to its local worklist, so the next send of the same study runs the full pipeline and all four checkpoints progress to `done`.
- R2. The reset must wipe **everything** from a demo environment: all ledger studies, all encrypted PHI in secure_ledger, all pending/in-flight Redis queue entries, and all objects in MinIO buckets (`originals/`, `anonymised/`, `processed/`).
- R3. The reset path must be guarded — usable only when the platform is running in demo mode. In production it must be unreachable.
- R4. Reset must be synchronous enough for the operator to know when it has completed — the UI should not say "reset" and then silently leave stale pipeline state for the next send.

**Folder Upload as Primary Path**
- R5. "Browse Folder" must be the primary upload call-to-action in the send panel (blue/primary button style, visually dominant).
- R6. The drop-zone copy must foreground whole-study uploads — e.g. "Drop a DICOM study folder or ZIP here" — rather than emphasizing individual files.
- R7. Multi-file study uploads (folder pick, folder drag-drop, or ZIP) must complete in a single user-visible operation — the operator sees one progress indicator, one completion toast, and one worklist row appear when the whole study is queued.

**Cross-Cutting Feedback**
- R8. When reset completes, the UI must show an unambiguous confirmation ("Demo reset — platform is clean") before the operator attempts the next upload. No silent clears.

## Success Criteria

- Operator can click "Reset demo" and immediately re-send the **same** study file, and all four checkpoints (Sent → Anon → AI → Result) progress to `done` on the worklist row.
- Operator selects a folder containing N DICOM files via "Browse Folder" → one row appears with `files_received: N` and the pipeline runs as a single study.
- Dragging a study folder or ZIP onto the drop zone produces the same result as Browse Folder.
- Reset endpoint returns an error (or is absent) when the platform is not in demo mode.

## Scope Boundaries

- **Not** a per-study reset. Full demo-wide wipe only.
- **Not** a backup/restore or snapshot mechanism. One-way destructive reset.
- **Not** available in production — the endpoint must be inert or absent when `DEMO_MODE` is not set.
- **Not** changing the pipeline's at-most-once guard itself. The guard is correct production behavior; demo UX changes around it, not the guard.
- **Not** auto-regenerating StudyInstanceUIDs on upload. Operators expect the study UID they sent to be the one the platform sees.
- **Not** a generic admin API. Scope is explicitly demo-only.

## Key Decisions

- **Reset goes through gateway, not direct DB/Redis/MinIO access from pacs-sim**: pacs-sim lives on the `frontend` network and must not gain `backend`/`storage` network membership just for this. A gateway endpoint is the correct seam.
- **Guard via `DEMO_MODE` env var on gateway**: simpler than auth/roles; the gateway rejects the call with 404 or 403 when the flag is unset. Matches the project pattern of "one env var, fail closed."
- **Full wipe, not selective**: per-study reset is messier (mid-flight jobs, partial MinIO cleanup, alias ↔ study mapping edge cases). A clean-slate wipe is unambiguous and mirrors what `make demo-reset` already does — we're just exposing it over HTTP so it doesn't require container restart.
- **Folder upload becomes primary CTA, not default**: we don't collapse to a single "Browse" button because folder pick and file pick have meaningfully different OS-level dialogs — conflating them would surprise users in both directions.

## Dependencies / Assumptions

- Gateway is already the single external HTTP entry and already talks to ledger DB, Redis, MinIO — no new connectivity needed.
- The existing `worklist.record_upload` and SSE wiring work correctly when the pipeline emits webhooks (verified from logs: first send of a study completes cleanly). The bug is strictly about re-sends after a demo run.

## Outstanding Questions

### Deferred to Planning

- [Affects R2][Technical] Whether to execute the wipe as one transaction per store (ledger, secure_ledger, Redis, MinIO) or orchestrate sequentially with best-effort cleanup — planning should decide failure semantics (abort vs. continue-on-error).
- [Affects R7][Technical] Whether the batch upload uses the existing `POST /api/send` endpoint (which already extracts ZIPs server-side) or whether N sequential POSTs stay — with a single post-all-files `loadWorklist()` call. The existing batch extraction path is probably sufficient; planning should confirm.
- [Affects R3][Technical] Whether `DEMO_MODE` is a new env var or whether an existing flag (e.g. auth mode) already signals demo context. Planning should search for the nearest existing signal before adding a new one.
- [Affects R8][Needs research] Whether the reset call should return when the last delete completes or when every consumer (anon_engine, forward_engine, result_engine workers) has also drained its in-memory state. The queue flush clears pending jobs, but workers may still be mid-processing a job that was picked up before the flush.

## Next Steps

→ `/ce:plan` for structured implementation planning
