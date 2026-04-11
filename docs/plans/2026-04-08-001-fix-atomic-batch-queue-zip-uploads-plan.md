---
title: "fix: Atomic batch queuing for ZIP uploads in PACS Simulator"
type: fix
status: completed
date: 2026-04-08
origin: docs/brainstorms/2026-04-08-001-fix-incomplete-study-download-requirements.md
---

# fix: Atomic batch queuing for ZIP uploads in PACS Simulator

## Overview

When a multi-file DICOM study is uploaded as a ZIP to the PACS Simulator, the queue worker thread can pick up and send a partial file list before ZIP extraction finishes. This causes two separate C-STORE associations for the same study, and the anon engine processes only the files from the first association — orphaning the rest.

## Problem Frame

Observed: a 51-file DICOM study uploaded as ZIP produces only 8 anonymised files. Logs show two EVT_RELEASED events at 18:05:17 and 18:05:19, with the anon engine completing anonymisation of 8 files at 18:05:18 — while the DICOM SCP was still receiving the remaining 43 files from a second association. The at-most-once guard blocks the second enqueue since the study is already past `received`.

Root cause: `send_files()` calls `queue.add_study_file()` per extracted file, releasing the lock between calls. The worker thread (0.5s poll) picks up the study after a few files are added, snapshots and sends them. When the study is marked "done", subsequent `add_study_file` calls create a fresh entry, producing a second C-STORE association.

(see origin: `docs/brainstorms/2026-04-08-001-fix-incomplete-study-download-requirements.md`)

## Requirements Trace

- R1. All extracted DICOM files from a ZIP must be added to the queue atomically — the worker must not pick up the study until every file is added.
- R2. All files sharing the same StudyInstanceUID must be sent in a single C-STORE association.
- R3. The extraction filter must accept all plausible DICOM file formats, not just `.dcm` and extensionless files.

## Scope Boundaries

- No changes to anon engine, restore engine, or gateway download endpoints — they are correct.
- No changes to non-ZIP single-file uploads — unaffected by this race.
- No re-anonymisation mechanism for already-orphaned files — a fresh upload after the fix suffices.

## Context & Research

### Relevant Code and Patterns

- `services/pacs_simulator/app/queue.py` — queue module with `_lock`, `_studies`, `_pending_studies`, `add_study_file()`, `_worker()`, `_send_study()`. The lock guards all shared state; the worker acquires it only to pop from `_pending_studies`.
- `services/pacs_simulator/app/main.py` — `send_files()` route handles ZIP extraction and calls `queue.add_study_file()` per file.
- `add_study_file()` already handles grouping by StudyInstanceUID and late-arriving files (appending when status is "queued" or "sending").
- `_send_study()` snapshots `entry["files"]` under lock, then sends the snapshot. Files added after the snapshot are silently lost for that send cycle.

## Key Technical Decisions

- **Batch function in queue.py** (R1, R2): Add `add_study_files_batch(files)` that acquires `_lock` once for all files. Since the worker acquires `_lock` to pop from `_pending_studies`, holding the lock during batch insertion guarantees the worker cannot see a partial batch. This is deterministic — unlike relying on the 0.5s sleep interval.
- **Permissive extraction filter** (R3): Replace the `.dcm`-or-no-extension filter with inclusion of all non-directory, non-macOS-metadata entries. Invalid files fail gracefully: pydicom parse failure in `add_study_file` → `file:{name}` study UID → C-STORE failure → study marked "failed". No silent data loss. (see origin)

## Open Questions

### Resolved During Planning

- **Should DICOM parsing happen inside or outside the lock?** Outside. Parsing is CPU-intensive and holding the lock during 51 pydicom reads would block the worker for seconds. Parse all files first, then add results under a single lock acquisition.
- **What about non-ZIP uploads?** Unchanged. Single-file uploads call `add_study_file()` directly — no race because there is only one file per call.

### Deferred to Implementation

- **Broadcast timing for batch adds:** The current `add_study_file` broadcasts a `queue_update` SSE event per file. The batch function should broadcast once after all files are added (one event with the final `files_total`), but the exact event shape can be decided during implementation.

## Implementation Units

- [x] **Unit 1: Add `add_study_files_batch()` to queue module**

  **Goal:** Provide an atomic batch-add function that holds the lock while inserting all files, preventing the worker from picking up a partial batch.

  **Requirements:** R1, R2

  **Dependencies:** None

  **Files:**
  - Modify: `services/pacs_simulator/app/queue.py`
  - Test: `services/pacs_simulator/tests/test_queue.py`

  **Approach:**
  - Extract the DICOM header parsing logic from `add_study_file` into a shared helper (e.g., `_parse_dicom_header(filename, data) -> (study_uid, display_name)`).
  - New function `add_study_files_batch(files: list[tuple[str, bytes]]) -> int`:
    1. Parse all files outside the lock (call `_parse_dicom_header` per file).
    2. Acquire `_lock` once.
    3. Group parsed files by `study_uid` and add them using the same insertion logic as `add_study_file` (create or append to existing entry, append to `_pending_studies` for new entries).
    4. Release the lock.
    5. Broadcast a single `queue_update` event per study with the final `files_total`.
    6. Return the total number of queued files.
  - `add_study_file` should be refactored to call `_parse_dicom_header` too, keeping the single-file path as a thin wrapper. This avoids code duplication.

  **Patterns to follow:**
  - Existing `add_study_file` insertion logic (study grouping, status checks, `_trim_history`).
  - Existing `_broadcast` pattern for SSE events.

  **Test scenarios:**
  - Happy path: Batch of 5 files with same StudyInstanceUID → all grouped into one study entry, `files_total` = 5, one entry in `_pending_studies`.
  - Happy path: Batch of 3 files spanning 2 StudyInstanceUIDs → two study entries, two entries in `_pending_studies`.
  - Edge case: Empty batch → returns 0, no entries created.
  - Edge case: Batch where some files fail pydicom parse → parsed files grouped by UID, unparseable files get `file:{name}` UIDs.
  - Integration: Worker thread cannot see the study in `_pending_studies` until all files from the batch are added (verify by checking `_pending_studies` length under lock after batch returns).

  **Verification:**
  - `add_study_files_batch` groups files correctly and returns accurate count.
  - Worker cannot interleave with batch insertion (lock-based guarantee).
  - Existing `add_study_file` still works for single-file uploads.

- [x] **Unit 2: Use batch function for ZIP extraction + permissive filter**

  **Goal:** Wire the batch function into `send_files()` and broaden the extraction filter to accept all non-directory files from ZIPs.

  **Requirements:** R1, R2, R3

  **Dependencies:** Unit 1

  **Files:**
  - Modify: `services/pacs_simulator/app/main.py`
  - Test: `services/pacs_simulator/tests/test_main.py`

  **Approach:**
  - In the ZIP extraction branch of `send_files()`:
    1. Extract all files from the ZIP into a list: include all entries that are not directories and not macOS metadata (`__MACOSX`, `._` prefix). Remove the current `.dcm`-or-no-extension filter.
    2. Call `queue.add_study_files_batch(batch)` instead of calling `queue.add_study_file()` per file.
  - Non-ZIP single-file uploads continue using `queue.add_study_file()` directly.

  **Patterns to follow:**
  - Existing ZIP extraction code in `send_files()` for macOS metadata filtering.
  - Existing `queue.add_study_file()` call pattern for non-ZIP uploads.

  **Test scenarios:**
  - Happy path: Upload a ZIP containing 3 `.dcm` files → `add_study_files_batch` called with 3 files, returns 3.
  - Happy path: Upload a ZIP containing `.ima` and extensionless DICOM files → all included (not filtered out).
  - Edge case: Upload a ZIP with macOS `__MACOSX/` and `._` entries → those are excluded, real files are included.
  - Edge case: Upload a ZIP with a mix of DICOM and non-DICOM files (e.g., `README.txt`) → all passed to batch function; non-DICOM files fail gracefully (get `file:{name}` study UID).
  - Edge case: Non-ZIP single file upload → still calls `add_study_file()` directly, not the batch function.
  - Error path: Upload a corrupt ZIP (`BadZipFile`) → falls through to single-file `add_study_file()` (existing behavior preserved).

  **Verification:**
  - A 51-file DICOM study uploaded as ZIP is sent in a single C-STORE association.
  - Files with non-`.dcm` extensions inside ZIPs are included.
  - Non-ZIP uploads are unaffected.

## System-Wide Impact

- **Interaction graph:** Only the PACS Simulator queue module and Flask routes are affected. No changes to DICOM SCP, anon engine, restore engine, gateway, or dashboard.
- **Error propagation:** Non-DICOM files in ZIPs fail at the C-STORE stage (pydicom parse failure in `_send_study`). This creates a "failed" study entry — same as existing behavior for invalid DICOM files.
- **State lifecycle risks:** None. The fix only changes when files are added to the in-memory queue; it does not affect MinIO writes, DB state, or Redis jobs.
- **Unchanged invariants:** Single-file uploads, the queue worker loop, C-STORE association lifecycle, and all downstream pipeline behavior remain unchanged.

## Risks & Dependencies

| Risk | Mitigation |
|------|------------|
| Holding lock during batch insert blocks worker briefly | Parsing happens outside the lock; only list appends happen under lock — microseconds per file, negligible for 51 files |
| Permissive filter includes non-DICOM files from ZIP | Graceful failure: pydicom parse → `file:{name}` UID → C-STORE fails → study marked "failed". No silent data corruption |

## Sources & References

- **Origin document:** [docs/brainstorms/2026-04-08-001-fix-incomplete-study-download-requirements.md](docs/brainstorms/2026-04-08-001-fix-incomplete-study-download-requirements.md)
- Related code: `services/pacs_simulator/app/queue.py` (queue module), `services/pacs_simulator/app/main.py` (Flask routes)
- Diagnostic evidence: MinIO bucket listing (51 originals, 8 anonymised), anon engine log ("found 8 file(s)"), DICOM SCP log (two EVT_RELEASED events)
