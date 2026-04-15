---
title: "fix: All-tags silent failure and SR DICOM compliance"
type: fix
status: active
date: 2026-04-15
origin: docs/brainstorms/2026-04-15-011-pacs-sim-all-tags-bug-and-sr-compliance-requirements.md
---

# fix: All-tags silent failure and SR DICOM compliance

## Overview

Two bugs block demo functionality: the "Show all tags" toggle silently does nothing because `document.getElementById` receives a CSS-escaped UID instead of the literal element ID string; and the SR DICOM file produced by the AI vendor simulator crashes third-party viewers because required coded-concept attributes are missing.

## Problem Frame

See origin document.

- **Bug 1**: `fetchAndRenderAllTags(uid)` calls `document.getElementById(`all-tags-slot-${cssEscape(uid)}`)`. `CSS.escape()` transforms a DICOM UID like `1.2.840.10008.5.1` into `\31 .2.840...` — a string that never matches a literal element ID. The slot div is never found, so the function silently returns. `fetchAndRenderAnonHeaders` has the identical bug for `phi-slot-${cssEscape(uid)}`.
- **Bug 2**: `_build_sr()` builds a content item without `ConceptNameCodeSequence`. DICOM SR viewers call into that attribute assuming it is present (`CodeValue`, `CodingSchemeDesignator`, `CodeMeaning`), crashing with `TypeError: Cannot destructure property 'CodeValue' of 'a' as it is undefined`. The SR also lacks the mandatory `CompletionFlag` and `VerificationFlag` dataset-level attributes.

## Requirements Trace

- R1. Show-all-tags resolves slot div with literal UID (not CSS-escaped)
- R2. Fetch error displays error message in slot (no silent failure)
- R3. Each `ContentSequence` item has a `ConceptNameCodeSequence` with `CodeValue`, `CodingSchemeDesignator`, `CodeMeaning`
- R4. SR dataset has `CompletionFlag = "COMPLETE"` and `VerificationFlag = "UNVERIFIED"`
- R5. SR opens in standard DICOM viewers without JS crash

## Scope Boundaries

- Bug 1: two one-line JS changes in `index.html` plus an error-path addition — no backend change
- Bug 2: `_build_sr()` only — SR content, send logic, AE config, StudyInstanceUID assignment, and platform receipt handling are unchanged
- No changes to `fetchAndRenderAnonHeaders` behaviour beyond fixing the getElementById call

## Context & Research

### Relevant code

**Bug 1 — index.html**

Slot IDs are rendered at line 886 as:
```javascript
const escapedUid = escHtml(s.study_uid);
// …
<div id="phi-slot-${escapedUid}"></div>
<div id="all-tags-slot-${escapedUid}"></div>
```
`escHtml` does HTML entity encoding only — for DICOM UIDs (digits and dots) it returns the literal string unchanged. The IDs are therefore the plain UID strings.

The fetch functions then look up those IDs using `CSS.escape()`, which produces a different string → slot never found.

Both broken calls:
- `fetchAndRenderAnonHeaders` line ~964: `document.getElementById(`phi-slot-${cssEscape(uid)}`)`
- `fetchAndRenderAllTags` line ~1064: `document.getElementById(`all-tags-slot-${cssEscape(uid)}`)`

`cssEscape` IS correct in `flashRow` (`document.querySelector`) because querySelector uses CSS selector syntax.

**Bug 2 — ai_vendor_simulator/main.py `_build_sr()`**

Current content item (lines 202–206):
```python
content_item = pydicom.Dataset()
content_item.RelationshipType = "CONTAINS"
content_item.ValueType = "TEXT"
content_item.TextValue = MOCK_REPORT_TEXT
ds.ContentSequence = Sequence([content_item])
```

Missing from `content_item`: `ConceptNameCodeSequence` (Sequence with one Dataset carrying `CodeValue`, `CodingSchemeDesignator`, `CodeMeaning`).

Missing from `ds`: `CompletionFlag = "COMPLETE"` and `VerificationFlag = "UNVERIFIED"`.

Valid minimal DCM-scheme coded entry for a text observation:
```
CodeValue = "121070"          # Findings
CodingSchemeDesignator = "DCM"
CodeMeaning = "Findings"
```

### Test files

- Bug 1: `services/pacs_simulator/tests/test_index_html.py` — extend existing Unit 8 all-tags block
- Bug 2: `services/ai_vendor_simulator/tests/test_main.py` — extend existing SR-building block

### Institutional learnings

None from `docs/solutions/` relevant to these changes.

## Key Technical Decisions

- **Use `uid` directly in `getElementById`**: `getElementById` takes a literal string; CSS.escape is for CSS selectors only. Fix applies to both `phi-slot` and `all-tags-slot` lookups.
- **DCM coding scheme for ConceptNameCodeSequence**: using code `121070` ("Findings") satisfies viewer requirements without claiming clinical accuracy.
- **`UNVERIFIED` for VerificationFlag**: appropriate for a simulated AI report; `COMPLETE` for CompletionFlag indicates the content is final.

## Implementation Units

- [ ] **Unit 1: Fix getElementById calls in index.html (R1, R2)**

**Goal:** Make `fetchAndRenderAnonHeaders` and `fetchAndRenderAllTags` find their slot divs by replacing `cssEscape(uid)` with `uid` in both `getElementById` calls. Add a visible error fallback to `fetchAndRenderAllTags` for fetch failures.

**Requirements:** R1, R2

**Dependencies:** None

**Files:**
- Modify: `services/pacs_simulator/app/static/index.html`
- Test: `services/pacs_simulator/tests/test_index_html.py`

**Approach:**
- In `fetchAndRenderAnonHeaders` (~line 964): change `` `phi-slot-${cssEscape(uid)}` `` → `` `phi-slot-${uid}` ``
- In `fetchAndRenderAllTags` (~line 1064): change `` `all-tags-slot-${cssEscape(uid)}` `` → `` `all-tags-slot-${uid}` ``
- In `fetchAndRenderAllTags`, the `catch` block (or the early-return when slot is null) should set `slot.innerHTML` to an error message string rather than silently returning; add a catch-block error render if one is absent.

**Patterns to follow:**
- `fetchAndRenderAnonHeaders` error handling pattern for comparison
- `flashRow` in the same file — cssEscape remains correct there (querySelector)

**Test scenarios:**
- Happy path: the string `` `all-tags-slot-${cssEscape( `` does NOT appear in `fetchAndRenderAllTags` body
- Happy path: the string `` `phi-slot-${cssEscape( `` does NOT appear in `fetchAndRenderAnonHeaders` body
- Happy path: `` `all-tags-slot-${uid}` `` (literal) IS present in `fetchAndRenderAllTags`
- Error path: `fetchAndRenderAllTags` catch block sets slot.innerHTML (contains some error text)
- Regression: `cssEscape` still exists in the file (used by `flashRow` — must not remove the helper)
- Regression: `flashRow` still contains `cssEscape` (querySelector usage untouched)

**Verification:**
- Clicking "Show all tags" on an anonymised study renders the tag table without requiring a page reload.
- Fetching `/api/worklist/<uid>/all-tags` works — the slot fills with data.
- If the fetch fails, an error string appears in the slot div.

---

- [ ] **Unit 2: Add ConceptNameCodeSequence, CompletionFlag, VerificationFlag to _build_sr (R3, R4)**

**Goal:** Make the SR produced by the AI vendor simulator open in standard DICOM viewers without a `CodeValue` crash.

**Requirements:** R3, R4, R5

**Dependencies:** None

**Files:**
- Modify: `services/ai_vendor_simulator/ai_vendor_simulator/main.py`
- Test: `services/ai_vendor_simulator/tests/test_main.py`

**Approach:**
- After setting `content_item.TextValue`, add a `ConceptNameCodeSequence`:
  ```python
  concept = pydicom.Dataset()
  concept.CodeValue = "121070"
  concept.CodingSchemeDesignator = "DCM"
  concept.CodeMeaning = "Findings"
  content_item.ConceptNameCodeSequence = Sequence([concept])
  ```
- After `ds.ContentSequence = Sequence([content_item])`, add:
  ```python
  ds.CompletionFlag = "COMPLETE"
  ds.VerificationFlag = "UNVERIFIED"
  ```

**Patterns to follow:**
- Existing `Sequence([...])` pattern already used for `ContentSequence` in the same function
- `pydicom.Dataset()` for building the coded entry sub-dataset

**Test scenarios:**
- Happy path: `sr.ContentSequence[0]` has a `ConceptNameCodeSequence` attribute
- Happy path: `ConceptNameCodeSequence[0].CodeValue == "121070"`
- Happy path: `ConceptNameCodeSequence[0].CodingSchemeDesignator == "DCM"`
- Happy path: `ConceptNameCodeSequence[0].CodeMeaning` is a non-empty string
- Happy path: `sr.CompletionFlag == "COMPLETE"`
- Happy path: `sr.VerificationFlag == "UNVERIFIED"`
- Regression: existing tests (`test_build_sr_has_content_sequence`, `test_build_sr_has_correct_sop_class`, etc.) all pass unchanged

**Verification:**
- `_build_sr` returns a dataset with `CompletionFlag`, `VerificationFlag`, and a `ConceptNameCodeSequence` on each content item.
- The SR `.dcm` file opens in an online DICOM viewer (e.g., dicomviewer.com) without a `TypeError` on `CodeValue`.

---

- [ ] **Unit 3: Rebuild Docker images (R1–R5 live)**

**Goal:** Replace both running containers so the fixes are live.

**Requirements:** All (deploy)

**Dependencies:** Units 1 and 2 committed

**Files:** None — deploy action only

**Approach:**
- Run `docker compose up --build pacs-simulator ai-vendor-simulator -d` to rebuild both images from current source and replace the running containers.

**Verification:**
- `GET http://localhost:3002/` returns HTML without `cssEscape` in the `fetchAndRenderAllTags` function body.
- Clicking "Show all tags" on an anonymised study expands the tag table.
- The next AI SR sent from the simulator opens in a DICOM viewer without a crash.

## System-Wide Impact

- All changes are confined to two services (`pacs_simulator` and `ai_vendor_simulator`). No backend routes, SSE handlers, database schema, or other services are affected.
- The SR content (report text, StudyInstanceUID routing) is unchanged — only metadata attributes are added.

## Risks & Dependencies

| Risk | Mitigation |
|------|------------|
| `cssEscape` call in `flashRow` must not be removed | Test regression: assert `flashRow` body still contains `cssEscape`; fix targets `fetchAndRenderAllTags` and `fetchAndRenderAnonHeaders` only |
| `ConceptNameCodeSequence` Sequence nesting must be correct | Existing pattern for `ContentSequence = Sequence([...])` is the reference; same constructor call |
| Docker rebuild picks up uncommitted changes | Commit Units 1–2 before running Unit 3 |

## Sources & References

- **Origin document:** docs/brainstorms/2026-04-15-011-pacs-sim-all-tags-bug-and-sr-compliance-requirements.md
- Code under fix: `services/pacs_simulator/app/static/index.html` lines ~964, ~1064
- Code under fix: `services/ai_vendor_simulator/ai_vendor_simulator/main.py` `_build_sr()` lines ~202–208
- Test files: `services/pacs_simulator/tests/test_index_html.py`, `services/ai_vendor_simulator/tests/test_main.py`
