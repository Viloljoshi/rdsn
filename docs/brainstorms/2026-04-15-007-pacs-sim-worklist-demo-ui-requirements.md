---
date: 2026-04-15
topic: pacs-sim-worklist-demo-ui
---

# PACS Simulator — Worklist-Style Demo UI

## Problem Frame

The end-to-end pipeline is built and plumbed: PACS Simulator sends a DICOM study
→ anonymisation engine strips PHI → forward engine C-STOREs to the AI vendor
simulator → AI vendor generates a Basic Text SR → result engine re-identifies
and C-STOREs the SR back to the PACS Simulator. Every hop works.

The PACS Simulator UI, however, does not tell this story in a way a demo
audience can follow. Today it shows four disconnected panels (Send DICOM Files,
Send Queue, Received Results, Studies). The audience sees a study get uploaded
in one panel, a queue count update in another, a status change in a third, and
eventually a new filename in a fourth — without any visual link between them.
Worse, the demo cannot visually prove PHI was actually stripped and cannot show
the AI report content — the two moments that carry the entire sales narrative.

The goal is to rework the PACS Simulator UI to look and behave like a standard
hospital PACS worklist — one unified study list where every row shows the full
lifecycle and a detail view lets a presenter prove anonymisation happened and
show what the AI vendor reported back.

## Requirements

**Worklist Layout & Toolbar**

- R1. Replace the current four-panel layout (Send / Queue / Received Results /
  Studies) with a single worklist page. The top of the page is a sticky toolbar
  with three actions: `+ Send Study`, `Refresh`, `Reset demo`. A study count is
  visible on the right of the toolbar.
- R2. `+ Send Study` opens the existing drop zone + Browse Files + Browse Folder
  affordances in an inline panel or modal that the presenter can dismiss once
  the upload is queued. No functional change to upload behavior — drop zone
  fixes from `2026-04-15-006` remain in effect.
- R3. `Refresh` re-fetches the worklist. `Reset demo` clears the pacs-simulator's
  local worklist cache and received-results store for a fresh demo run; it does
  not touch platform state (no `make demo-reset`-equivalent work).
- R4. The main content area is a single table (the worklist). No other
  panels exist on the page. Responsive on a laptop screen (Zoom screen-share
  resolution).

**Worklist Row Data**

- R5. Each row represents one study, keyed by Study Instance UID. A study that
  was uploaded appears as a row immediately on upload, before the pipeline
  begins — never after.
- R6. Columns, left to right: Patient (Name + ID), Accession #, Study Date,
  Modality, Files (count), Sent (✓/spinner/–), Anon (✓/spinner/–),
  AI (✓/spinner/–), Result (✓/spinner/–), Updated (relative time).
- R7. On upload (`POST /api/send`), the pacs-simulator parses each DICOM file's
  headers and extracts: `PatientName`, `PatientID`, `PatientBirthDate`,
  `AccessionNumber`, `StudyDate`, `StudyDescription`, `Modality`, `InstitutionName`,
  `ReferringPhysicianName`, `StudyInstanceUID`. These values are cached in an
  in-memory map keyed by `StudyInstanceUID` inside the pacs-simulator process.
  Values are never sent back to the gateway.
- R8. The four pipeline checkpoints map to platform statuses as follows:
  - **Sent** = `receiving` → `received` (spinner during receiving, ✓ at received)
  - **Anon** = `anonymising` → `anonymised` (spinner during anonymising, ✓ at anonymised)
  - **AI** = `forwarding` → `forwarded` → `results_received` (spinner during forwarding, ✓ at results_received; ✗ on `forwarding_failed`)
  - **Result** = SR arrived on the pacs-simulator's SCP (keyed by StudyInstanceUID) (✓ when arrived)
- R9. Rows are ordered newest-first by most recent status update. SSE events
  (`study_status`, `result_received`, `queue_update`) update row state in place
  with no page reload.

**Row Detail Panel**

- R10. Clicking a row toggles an inline detail panel below the row (accordion).
  Only one detail panel may be open at a time. A second click (or clicking a
  different row) collapses the current one.
- R11. The detail panel has three tabs or stacked sections:
  1. **Study info** — all cached original DICOM header values (from R7), plus
     alias_id, anon_sop_uid (when available), and upload timestamp.
  2. **Anonymisation proof** — side-by-side Original vs Anonymised table (R12–R14).
  3. **AI report** — parsed SR text, SR generation time, source AE title, SOP
     Class (R15–R16).
- R12. The Anonymisation proof table has a fixed list of tags: PatientName,
  PatientID, PatientBirthDate, PatientSex, AccessionNumber, StudyDate,
  StudyTime, StudyDescription, StudyInstanceUID, SeriesInstanceUID,
  SOPInstanceUID, InstitutionName, ReferringPhysicianName, OperatorsName,
  StationName. Left column: original value from R7 cache. Right column: value
  from anonymised DICOM fetched via `/api/studies/<alias_id>/anonymised`.
- R13. Values that were stripped (empty/absent in anonymised) render with a
  strike-through in the left column and a red "removed" marker in the right.
  Values that were replaced (e.g. UIDs, alias insertion) render both sides with
  a blue "changed" marker. Untouched tags render plainly on both sides.
- R14. Anonymised DICOM is fetched lazily when the Anonymisation proof tab is
  opened for the first time, cached per-row for the session so it does not
  re-fetch on every click. A loading spinner shows during the fetch; errors
  show inline in the tab with a retry action.
- R15. When a Basic Text SR arrives at the PACS Simulator's SCP for a
  StudyInstanceUID, the SCP parses the SR's `ContentSequence` and extracts the
  first `TextValue` (or the concatenation of TextValues, newline-separated, if
  multiple). This text is stored in the in-memory result store alongside the
  filename/timestamp/SOP class fields that already exist.
- R16. The AI report section displays: report text (monospace block), SR
  generation time (from SR ContentDate/Time), source AE title (from association),
  SOP Class, and an empty-state ("Awaiting AI report…") when no SR has arrived yet.
- R17. The detail panel exposes one action: `Download anonymised DICOM` —
  a button that hits `/api/studies/<alias_id>/anonymised` and triggers a
  browser download.

**Demo Story Wiring**

- R18. The worklist must update live during a demo without manual refresh: the
  checkpoint icons animate between state changes (at least a subtle transition),
  and a newly-arrived AI report flashes the Result column briefly.
- R19. An empty worklist shows a friendly empty state: "No studies yet. Click
  + Send Study to begin the anonymisation pipeline."
- R20. The worklist survives the presenter uploading mid-session, the anonymised
  fetch failing, and the SR never arriving (one of the studies stays at AI
  spinner) — no row disappears, no uncaught errors surface in the UI.

## Success Criteria

- A presenter uploading one multi-file CT study via the `+ Send Study` toolbar
  can narrate, without switching views or panels: "there's the study we just
  sent (row appears), now it's anonymising (Anon spinner), now it's with the AI
  vendor (AI spinner), now the report is back (Result ✓)". All four checkpoints
  tick in under 20 seconds with `AI_PROCESSING_DELAY_SECONDS=3`.
- Clicking the row and switching to Anonymisation Proof shows a clear,
  audience-legible diff where at least PatientName, PatientID, AccessionNumber,
  and ReferringPhysicianName are visibly stripped. The presenter can say
  "everything on the left was in the original; everything in red was removed
  before it left the network."
- Clicking AI Report shows the mock report text ("No significant findings
  detected. Analysis generated by demo AI vendor.") with a timestamp.
- Dropping three studies in a row produces three worklist rows, each
  independently advancing through its own pipeline, no cross-talk.
- The PACS Simulator UI looks like something a radiology IT person would
  recognise as a worklist (table, toolbar, row detail) — not like an internal
  testing console.

## Scope Boundaries

- No DICOM viewer / image rendering — PACS Simulator remains a sender +
  report viewer, not a diagnostic workstation. No pixel rendering of any modality.
- No patient search / filter / sort controls in this pass. The worklist is
  newest-first and unfiltered. (May add later if a demo needs it.)
- No multi-study batch actions (no "send all", no "download all anonymised").
- No PDF or print export of the report.
- No platform-side changes beyond what already exists. The gateway's
  `/studies/<id>/anonymised` endpoint, the webhook transport, SSE events, and
  the study status state machine are all used as-is.
- No changes to the AI Vendor Simulator beyond what's already in `2026-04-14-005`
  and `2026-04-15-006`. SR generation, SCP, HTTP status UI — all unchanged.
- No authentication, role model, or multi-tenant behavior added to the
  pacs-simulator UI. Demo-only tool, internal network.
- No persistence across container restarts. Header cache and received SR text
  are in-process memory; `Reset demo` and container restart both clear them.
- No dashboard (Next.js) changes. This is strictly a pacs-simulator change.

## Key Decisions

- **Single worklist, no dashboards**: Replaces the four-panel layout rather
  than layering a fifth view on top. Reduces the cognitive load of the demo and
  makes every row self-contained.
- **Local header cache is safe**: The pacs-simulator holds the pre-anonymisation
  DICOM files in-process for the session anyway (Flask request body). Parsing
  and caching selected tags in the same process does not cross any PHI boundary
  — the data never goes back to the gateway, backend, or audit log. This is
  exactly what a real hospital PACS does.
- **Side-by-side tag diff beats a "N tags stripped" counter**: The audience
  needs to *see* Patient Name disappear. A number doesn't land. The table is
  worth the added fetch.
- **SR text parsing in the SCP**: The SCP already has the SR dataset in
  `handle_store`; extracting `ContentSequence[0].TextValue` is two lines. No
  reason to defer this.
- **Four-checkpoint status model over a per-state enum**: Shields the audience
  from the internal 15-state machine. The presenter never has to explain what
  `results_received` vs `reidentifying` vs `ai_result_delivered` means.
- **Accordion detail over modal**: Keeps the worklist visible while showing
  detail — the presenter can still see a second study advance in the background
  while narrating the first.

## Dependencies / Assumptions

- The gateway already exposes `/studies/<alias_id>/anonymised`, which the
  pacs-simulator already proxies as `/api/studies/<alias_id>/anonymised`.
- SSE events `study_status`, `queue_update`, and `result_received` are already
  being broadcast to connected clients; R9 / R18 rely on them continuing to be
  emitted for every relevant state transition, including `forwarding`,
  `forwarded`, `results_received`, and `ai_result_delivered`.
- The platform emits a webhook / study_status event when a study reaches
  `ai_result_delivered`, and the pacs-simulator's SCP separately receives the
  SR via C-STORE. Both signals carry enough info to key on StudyInstanceUID.
- `dicom-study-data/` (recently appeared in repo) contains realistic
  multi-file CT studies that make the PHI diff visually clear (per Lumus demo
  strategy R12). If not, a TCIA sample is used.
- `AI_PROCESSING_DELAY_SECONDS` is set to 3 by default; success criteria timing
  assumes this.

## Outstanding Questions

### Deferred to Planning

- [Affects R8][Technical] Confirm which SSE event types the pacs-simulator
  currently receives for the AI routing branch (`forwarding`, `forwarded`,
  `results_received`, `ai_result_delivered`). If any are missing, decide
  whether to (a) poll `/api/studies` to fill gaps or (b) add the missing
  webhook emissions on the backend.
- [Affects R14][Technical] Confirm the response shape of
  `/api/studies/<alias_id>/anonymised` — specifically whether it returns a
  single file or a multi-part payload, and whether headers alone can be
  obtained without downloading the full DICOM pixel data. If only the full
  file is available, evaluate whether parsing pydicom on the browser side
  (via a helper endpoint) or on the pacs-simulator server is simpler.
- [Affects R7][Technical] Decide where DICOM header parsing happens during
  upload — inline in `/api/send` (blocks the request until parsed) or in the
  existing queue worker thread (row appears with placeholder metadata, fills
  in moments later). Inline is simpler; worker is more responsive if uploads
  are large.
- [Affects R15][Needs research] Confirm which SR `ContentSequence` path the
  ai-vendor-simulator actually populates and whether any future SR types
  (Enhanced SR, Comprehensive SR) would break the extraction. Minimal parser
  should degrade gracefully ("SR content unreadable") rather than crash.
- [Affects R3][Technical] Decide whether `Reset demo` clears only the
  pacs-simulator's local caches (worklist, header map, received SR store) or
  also proxies a gateway call to hide/delete studies. Recommend local-only
  for scope but confirm before planning.

## Next Steps

→ `/ce:plan` for structured implementation planning
