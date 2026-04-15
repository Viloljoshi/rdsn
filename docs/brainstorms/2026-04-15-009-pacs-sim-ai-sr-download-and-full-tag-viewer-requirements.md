---
date: 2026-04-15
topic: pacs-sim-ai-sr-download-and-full-tag-viewer
---

# PACS Sim: AI SR Download Button + Full DICOM Tag Viewer

## Problem Frame

The PACS Simulator detail panel has two gaps for demo operators:

1. **AI SR result is text-only.** The AI Report section shows the extracted text from the SR,
   but there is no way to download the original DICOM SR file. Operators cannot hand it to a
   radiologist or open it in a local DICOM viewer to validate the vendor's output.

2. **Anonymisation proof shows only 16 tags.** The PHI-diff table is limited to `_DIFF_TAGS`
   (16 curated fields). Operators cannot see the full DICOM header to confirm that private tags,
   obscure PHI fields, and custom vendor tags were also stripped or substituted.

Both gaps make it harder to demonstrate the platform's correctness in a live clinical evaluation.

## Requirements

**AI SR Download**
- R1. When the AI Report section of a worklist row's detail panel contains a received SR result,
  display a "Download SR" button alongside the report text.
- R2. Clicking "Download SR" downloads the raw DICOM SR file (`.dcm`) for that result to the
  operator's local machine. The filename should be `<sop_instance_uid>.dcm`.
- R3. The button must be disabled (greyed, non-clickable) when no SR result has been received yet
  for the study. The "Awaiting AI report…" state should not show a broken download link.
- R4. The backend stores the raw DICOM bytes received at the SCP handler so they can be served.
  Storage is in-process, bounded by the existing `MAX_RESULTS = 500` cap in `scp.py`.
  A new endpoint `/api/scp-results/<sop_instance_uid>` streams the raw bytes as
  `application/dicom` with `Content-Disposition: attachment; filename=<uid>.dcm`.
- R5. The endpoint returns 404 when the requested `sop_instance_uid` is not found in the
  in-memory results (e.g., after a reset, or if the result has aged out of the 500-entry cap).

**Full DICOM Tag Viewer**
- R6. Add an expand/collapse toggle next to the "Download anonymised" button in the
  Anonymisation Proof section of the detail panel.
  Label: "Show all tags" (collapsed) / "Hide tags" (expanded).
- R7. When expanded, display all DICOM attributes present in the first `.dcm` file of the
  anonymised study ZIP. Show each attribute as a row with: tag keyword (or hex tag address if
  no keyword), tag group/element in hex (e.g., `(0010,0010)`), VR, and value (truncated to
  200 chars if very long, with a tooltip or `…` indicator).
- R8. The full tag list is fetched lazily — only when the operator first expands the panel for
  a given study. It is cached per `study_uid` for the session (same lifetime as the existing
  `_anonCache`).
- R9. A new server endpoint `/api/worklist/<uid>/all-tags` returns all DICOM attributes from
  the first `.dcm` in the anonymised ZIP as JSON. Reuses the existing anonymised-ZIP fetch
  logic. The existing `/api/worklist/<uid>/anonymised-headers` endpoint is unchanged.
- R10. While the full tag list is loading, show a spinner in the expanded area. If the fetch
  fails, show an inline error message in the expanded area.
- R11. The toggle must be disabled when `alias_id` is not yet available (study not yet
  anonymised), matching the behaviour of the existing "Download anonymised" button.

## Success Criteria

- An operator can click "Download SR" and open the file in OsiriX, Horos, or any DICOM viewer
  to see the AI vendor's SR tags and content.
- An operator can expand the full tag viewer and see 50+ DICOM attributes from the anonymised
  file, confirming that `PatientName`, `PatientID`, and all private tags are absent or replaced.
- Both controls are cleanly disabled in the "not yet available" state and do not cause errors.
- No regressions to the existing PHI-diff table or anonymised download button.

## Scope Boundaries

- No in-browser DICOM viewer. The SR download is a file download to the operator's local machine.
- No change to the existing `/api/worklist/<uid>/anonymised-headers` endpoint or `_DIFF_TAGS`.
- No pixel data rendered for image series. `stop_before_pixels=True` is used in tag parsing.
- Pixel data tags (7FE0,0010) should be omitted or shown as `[binary, N bytes]` rather than
  the raw bytes, to keep the JSON response reasonable in size.
- The full tag viewer shows only the first DICOM file in the ZIP (same as the PHI-diff table).
- SR byte storage uses the existing in-process `scp._results` list bounded at MAX_RESULTS.
  No persistent disk storage.

## Key Decisions

- **Raw bytes stored in SCP handler**: `handle_store()` already has the full `event.dataset`
  object. Adding `raw_bytes: bytes` to the entry dict (via `io.BytesIO` + pydicom write) is
  the cheapest path. SR files are typically 2–50 KB each, so 500 × 50 KB = 25 MB worst-case
  in-process memory, acceptable for a demo service.
- **Separate endpoint for SR download vs. inline data URL**: A dedicated endpoint keeps the
  worklist JSON small and avoids base64-encoding large files into SSE payloads.
- **New `/all-tags` endpoint rather than extending `/anonymised-headers`**: The existing
  endpoint is tested, cached, and consumed by the PHI-diff table. Separating them avoids
  breaking that contract and lets the two caches have independent lifetimes.
- **Full tag viewer cache stored in `_anonCache`**: The existing frontend `_anonCache` Map can
  hold a separate key (e.g., `all:${uid}`) or a parallel `_allTagsCache` Map can be used.
  Either works; the plan can decide.

## Dependencies / Assumptions

- pydicom is already a dependency of `pacs_simulator`.
- The anonymised study ZIP is already accessible via `_proxy_stream("/studies/<alias_id>/anonymised")`.
- The SCP handler `handle_store()` already calls `event.dataset` — writing back to bytes
  requires `pydicom.dcmwrite` into an `io.BytesIO` buffer.

## Outstanding Questions

### Deferred to Planning
- [Affects R4][Technical] Confirm that `pydicom.dcmwrite(buf, event.dataset, write_like_original=True)`
  round-trips correctly for all SOP classes the AI vendor sends. The plan should verify this
  or add a fallback.
- [Affects R7][Technical] Determine the best pydicom API for iterating all attributes
  (e.g., `ds.iterall()` vs `iter(ds)` with nested sequences) and how to handle nested
  sequence items in the tag viewer display.
- [Affects R7][Technical] Decide whether to flatten sequence items into numbered rows
  (e.g., `ContentSequence[0].TextValue`) or render them as `[Sequence, N items]`. Flattening
  is more useful but more complex to implement.

## Next Steps
→ `/ce:plan` for structured implementation planning
