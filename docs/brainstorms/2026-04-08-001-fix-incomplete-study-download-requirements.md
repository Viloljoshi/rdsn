---
date: 2026-04-08
topic: fix-incomplete-study-download
---

# Fix Incomplete Study Download — Race Condition in ZIP Upload Batching

## Problem Frame

When a user uploads a multi-file DICOM study as a ZIP to the PACS Simulator, the downloaded anonymised and restored ZIPs contain only a fraction of the original files (e.g. 8 of 51). The root cause is a race condition between ZIP extraction and the queue worker thread: the worker picks up and sends a partial file list before all files have been extracted from the ZIP, resulting in two separate C-STORE associations. The first association triggers anonymisation with only the files available at that moment; the second association's files arrive after the study is already marked `anonymised`, so they are orphaned in `originals/` and never processed.

## Requirements

**Atomic batch queuing**
- R1. When a ZIP archive is uploaded, all extracted DICOM files must be added to the send queue atomically — the worker thread must not be able to pick up the study until every file from the ZIP has been added.
- R2. All files from a single ZIP that share the same StudyInstanceUID must be sent in a single C-STORE association, ensuring EVT_RELEASED fires only once for the complete study.

**ZIP extraction robustness**
- R3. The extraction filter must accept all plausible DICOM file formats inside a ZIP, not just `.dcm` and extensionless files. Files with extensions like `.ima`, `.img`, or numeric-only extensions (common in DICOM exports) must not be silently skipped.

## Success Criteria

- A 51-file DICOM study uploaded as a ZIP produces 51 anonymised files in MinIO and a download ZIP of the corresponding size.
- The restored download (after send-back) also contains all 51 files.
- Only one C-STORE association is opened per study per ZIP upload.

## Scope Boundaries

- No change to the anon engine, restore engine, or gateway download endpoints — those are correct; the bug is upstream in the PACS Simulator queuing.
- No change to non-ZIP single-file uploads — those are unaffected by this race.
- No re-anonymisation mechanism for already-orphaned files — a fresh upload after the fix is sufficient.

## Key Decisions

- **Batch function in queue.py**: Add an `add_study_files(files)` method that acquires the lock once for all files, preventing the worker from seeing a partial batch. This is more robust than relying on the worker's 0.5s sleep interval.
- **Permissive extraction filter**: Rather than maintaining an allowlist of DICOM extensions, include all non-directory, non-macOS-metadata files from the ZIP. Invalid files will fail gracefully in `add_study_file` (pydicom parse failure → `file:{name}` study UID → fails at C-STORE → marked "failed").

## Next Steps

→ `/ce:plan` for structured implementation planning
