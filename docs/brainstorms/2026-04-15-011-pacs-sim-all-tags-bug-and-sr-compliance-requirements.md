---
date: 2026-04-15
topic: pacs-sim-all-tags-bug-and-sr-compliance
---

# Fix "Show all tags" silent failure and SR DICOM compliance

## Problem Frame

Two bugs block demo functionality:

1. The "Show all tags" toggle does nothing when clicked even though the button is enabled and the backend endpoint works. A `cssEscape()` call in `fetchAndRenderAllTags` transforms the DICOM UID (leading digit, dots) before passing it to `document.getElementById()`, which expects a literal string — the lookup always returns null and the function silently returns.

2. The SR DICOM file produced by the AI vendor simulator crashes third-party DICOM viewers with `TypeError: Cannot destructure property 'CodeValue'`. The SR is missing the required `ConceptNameCodeSequence` (which carries `CodeValue`, `CodingSchemeDesignator`, `CodeMeaning`) on content items, plus the mandatory `CompletionFlag` and `VerificationFlag` attributes.

## Requirements

**All-tags silent failure (Bug 1)**
- R1. Clicking "Show all tags" on an anonymised study displays the full DICOM tag table. The function must locate the slot div using the literal UID string, not a CSS-escaped variant.
- R2. If the fetch fails (e.g. network error or API error), an error message appears in the slot — silent failures are not acceptable.

**SR DICOM compliance (Bug 2)**
- R3. The SR built by `_build_sr()` includes a `ConceptNameCodeSequence` on each `ContentSequence` item, with `CodeValue`, `CodingSchemeDesignator`, and `CodeMeaning` attributes populated.
- R4. The SR includes `CompletionFlag` (value: `COMPLETE`) and `VerificationFlag` (value: `UNVERIFIED`) at the dataset level.
- R5. The corrected SR can be opened in standard DICOM SR viewers (e.g. Weasis, OHIF, dicomviewer.com) without a JavaScript crash on coded concept attributes.

## Success Criteria
- "Show all tags" expands and renders the tag table on the first click for any anonymised study.
- The SR `.dcm` file downloaded from the PACS Simulator opens in an online DICOM viewer without error.
- All existing pacs-simulator and ai-vendor-simulator tests continue to pass.

## Scope Boundaries
- Bug 1 fix is a one-line JS change in `index.html` — no backend change.
- Bug 2 fix is in `_build_sr()` only — SR content (the report text) and send logic are unchanged.
- No changes to the SR's StudyInstanceUID assignment, AE configuration, or C-STORE delivery path.
- No changes to how the platform (gateway, anon-engine, etc.) handles the SR on receipt.

## Key Decisions
- Use the plain `uid` (not CSS-escaped) in `getElementById` — CSS.escape is only appropriate for building CSS selectors, not element ID lookups.
- Use simple but valid DICOM coded entries (DCM coding scheme) for ConceptNameCodeSequence — the goal is viewer compatibility, not clinical accuracy.

## Next Steps
→ `/ce:plan` for structured implementation planning
