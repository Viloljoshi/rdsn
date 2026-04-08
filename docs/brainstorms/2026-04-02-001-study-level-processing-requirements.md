---
date: 2026-04-02
topic: study-level-processing
---

# Study-Level Processing & Retrieval

## Problem Frame

The current pipeline treats each incoming DICOM file as an independent unit: each `.dcm` overwrites `originals/{org_id}/{study_uid}.dcm`, and a single file is anonymised and made available for download. A real PACS study contains dozens to thousands of SOP instances (individual image frames). The current design would silently discard all but the last received file, producing incomplete and clinically meaningless output.

This feature re-architects the pipeline around the correct unit of work: the **study** — all SOP instances sharing a `StudyInstanceUID`, received across one or more C-STORE operations.

---

## Requirements

**Study Ingestion (DICOM SCP)**

- R1. Each received `.dcm` file is stored individually in object storage, keyed by its `SOPInstanceUID`, under a per-study prefix. Files for the same study accumulate without overwriting one another.
- R2. A new `receiving` status is introduced at the start of the pipeline. A study enters `receiving` as soon as its first file arrives and remains there until the study is queued for anonymisation.
- R3. The system tracks the count of files received and the timestamp of the most recently received file for each study.
- R4. When a DICOM association closes (primary trigger), any study in `receiving` state that received at least one file during that association is immediately queued for anonymisation and advances to `received`.
- R5. A background timer (fallback trigger) queues any study still in `receiving` state whose last file was received more than 5 minutes ago. This handles cases where the association release event is missed or a PACS reconnects and sends files across multiple associations.
- R6. A study is queued at most once. If R4 fires for an association and R5 later fires for the same study, the duplicate queue attempt is a no-op.

**Anonymisation Engine**

- R7. The anonymisation job identifies the full set of files belonging to a study (via the per-study storage prefix established in R1) and processes every file in the set.
- R8. All anonymised files from one study share the same `alias_id` and `alias_study_uid` but each receives a newly generated `SOPInstanceUID`.
- R9. Anonymised files are stored individually under a per-alias-id prefix in object storage.
- R10. The `anonymised` status is set only after every file in the study has been successfully processed. Partial completion does not advance the status.

**Study Retrieval (Download)**

- R11. `GET /studies/{alias_id}/anonymised` streams a ZIP archive containing all anonymised `.dcm` files for the study. The archive filename must be deterministic and human-readable (e.g. `study_{alias_id}.zip`).
- R12. `POST /studies/{alias_id}/deliver` accepts a destination AE title, host, and port, then pushes all anonymised files to the specified PACS via C-STORE. The study advances to `delivered` when all files have been successfully pushed.
- R13. Downloading the ZIP (R11) also advances the study to `delivered` once the response has been fully streamed.

**Study Restore**

- R14. `POST /studies/{alias_id}/restore` accepts a ZIP archive of processed `.dcm` files. The engine unpacks the archive and re-injects PHI into each file individually.
- R15. The existing DICOM SCP also accepts processed files sent back via C-STORE. The SCP identifies the target study by looking up the `alias_study_uid` embedded in the received files and routes the job to the restore queue.
- R16. Restore is complete only after every file in the processed set has been re-injected. Status advances to `restored` upon full completion.

---

## Success Criteria

- A 300-image CT study sent via C-STORE produces 300 anonymised `.dcm` files, all downloadable as a single ZIP with no missing instances.
- The anonymisation pipeline starts within 1 second of the PACS association closing under normal conditions.
- Studies that arrive fragmented across multiple associations or reconnects are still processed correctly via the timer fallback (within 5 minutes of the last file).
- A restored study re-downloaded as a ZIP contains the original PHI in every file.

---

## Scope Boundaries

- Per-file download endpoints (fetching individual SOP instances by UID) are out of scope.
- WADO-RS / DICOMweb is out of scope.
- Study-level progress tracking (e.g. "150/300 files anonymised") is not required in this iteration.
- Multi-organisation isolation rules are unchanged; this feature does not modify the `org_id` scoping model.

---

## Key Decisions

- **Hybrid completion detection (association-close + timer):** Association-close gives near-instant queueing for well-behaved PACS systems; the 5-minute timer handles fragmented sends and edge cases without requiring a longer wait universally.
- **Study as the queue unit, not the file:** The anonymisation job references a study prefix (all files) rather than a single object key. This eliminates the per-file overwrite bug in the current implementation.
- **Both ZIP and C-MOVE for retrieval:** ZIP covers HTTP clients and dashboard; C-MOVE covers PACS-to-PACS round-trips.
- **Both ZIP upload and C-STORE for restore:** Mirrors the retrieval decision; the SCP identifies restore-bound files by their embedded `alias_study_uid`.
- **New `receiving` pipeline state:** Distinguishes "files still arriving" from "study fully received and queued" (`received`). Required to make the timer fallback safe and idempotent.
- **No study row on empty association:** The DB row is only created once the first file is successfully stored. An association that produces zero stored files leaves no trace — no orphan cleanup needed.

---

## Dependencies / Assumptions

- The object storage prefix scheme (per-study, per-SOP key) must be established before any multi-file study is processed. This is a breaking change to the existing key layout.
- The `alias_study_uid` embedded in anonymised files (currently written by the anon engine) is the join key for the C-STORE restore path and must remain stable.
- The existing DICOM SCP (port 11112) serves double duty: receiving original studies and receiving restore-bound processed studies. The SCP distinguishes them by whether the incoming `StudyInstanceUID` matches a known `study_instance_uid` (original ingest) or a known `alias_study_uid` (restore ingest).

---

## Outstanding Questions

### Deferred to Planning

- [Affects R1, R9][Technical] Exact MinIO key patterns for originals and anonymised prefixes, and whether a manifest file per study is needed.
- [Affects R7][Technical] Job message format for multi-file studies — store a prefix string vs. a list of object keys.
- [Affects R3, R5][Technical] Whether `files_received` and `last_file_received_at` live in the `studies` table or a separate `study_files` table (which would also enable per-file audit).
- [Affects R12][Needs research] pynetdicom C-STORE SCU from the gateway service — confirm the library supports SCU mode alongside the existing SCP in the dicom_scp service, or whether a shared DICOM client module is needed.
- [Affects R14, R16][Technical] Maximum ZIP upload size limit and streaming vs. buffered unpack strategy in the restore engine.
- [Affects R15][Technical] How the SCP distinguishes restore-bound C-STORE from original-ingest C-STORE at the handler level (flag in dataset, separate AE title, or lookup by UID).

---

## Next Steps
→ `/ce:plan` for structured implementation planning.
