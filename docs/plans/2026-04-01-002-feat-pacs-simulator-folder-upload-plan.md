---
title: "feat: Add folder drag-and-drop and Browse Folder to PACS Simulator"
type: feat
status: completed
date: 2026-04-01
origin: docs/brainstorms/2026-04-01-pacs-simulator-folder-upload-requirements.md
---

# feat: Add Folder Drag-and-Drop and Browse Folder to PACS Simulator

## Overview

The PACS Simulator drop zone currently only handles flat file drops. This plan adds:
1. Recursive folder traversal on drag-and-drop (using the `webkitGetAsEntry` API)
2. A "Browse Folder" button alongside the existing "Browse Files" button

All changes are confined to `services/pacs_simulator/app/static/index.html`. The Flask backend is untouched.

## Problem Frame

Real DICOM studies are stored as folders (e.g. `StudyA/series1/IM001.dcm`). Requiring the presenter to select individual files during a live demo is friction. Folder upload lets them drop an entire exported study directory and watch all files queue automatically.

## Requirements Trace

- R1. Drop zone accepts dropped folders AND individual files (drag-and-drop)
- R2. Dropped folders are traversed recursively; every `.dcm` file at any depth is collected
- R3. A mix of files and folders dropped together is handled in one operation
- R4. Two browse buttons: **Browse Files** (existing) and **Browse Folder** (new)
- R5. Drop zone hint text updated: "Drop .dcm files or a folder here"
- R6. Only `.dcm` files (case-insensitive) enter the send queue
- R7. Count feedback after collection ("Found N files — queuing…"); "No .dcm files found" for empty results
- R8. Per-file queue status rows and send behaviour are unchanged

## Scope Boundaries

- Backend (`/api/send`, `main.py`) is not changed — already handles multi-file posts
- No folder hierarchy is preserved in queue rows — flat filename display only
- No `.zip` archive support
- No JS test framework is introduced — the project has no JS tests by design

## Context & Research

### Relevant Code and Patterns

- `services/pacs_simulator/app/static/index.html` — entire UI in one file; all CSS and JS inline
- Current drop handler (lines 205-209): uses `e.dataTransfer.files` (flat only) — the entry point to replace
- Current file input pattern (lines 66, 202-215): hidden `<input>`, click delegated from drop zone, `change` fires `sendFiles()` — exact pattern to clone for the folder input
- `sendFiles()` (lines 217-227): sequential `fetch` per file, already works; no changes needed
- Button classes: `.btn.btn-slate` and `.btn.btn-indigo` are in the existing CSS; use `.btn.btn-slate` for both browse buttons for visual parity
- `escHtml()` utility (lines 359-362): must be used for any filename rendered to the DOM

### Institutional Learnings

- No prior solutions in `docs/solutions/` for this domain — codebase patterns are the source of truth

## Key Technical Decisions

- **`webkitGetAsEntry()` for drag-and-drop, `webkitdirectory` attribute for Browse Folder**: Two separate browser APIs for the two entry points. Drag-and-drop requires manual recursion; `webkitdirectory` delivers all files automatically in `input.files`.
- **`readEntries()` must be called in a loop**: Chrome returns at most 100 entries per `readEntries()` call. Must call again until the callback receives an empty array. Skipping this silently truncates folders with >100 files.
- **`webkitGetAsEntry()` called synchronously**: `DataTransferItem` entries must be extracted before any `await` in the drop handler — the `dataTransfer` object is reset after the event tick.
- **Remove drop-zone click-to-browse-files delegation**: The current `dropZone.addEventListener('click', () => fileInput.click())` conflicts with explicit button clicks bubbling up. Replace with two dedicated buttons; the click-on-zone behavior is dropped in favour of explicit affordances.
- **No backend changes**: `request.files.getlist("file")` already accepts N files; `MAX_CONTENT_LENGTH` is 600 MB.
- **`.dcm` filter applied client-side**: Avoids uploading thumbnails, DICOMDIR, or other non-DICOM files that may exist in scanner-exported folders.

## Open Questions

### Resolved During Planning

- **Should we batch files into one POST or keep one POST per file?** Keep one POST per file (existing `sendFiles` pattern). Per-file granularity gives the presenter real-time queue row feedback; the backend supports both modes equally.
- **Does `webkitdirectory` handle nested subdirectories?** Yes — the browser populates `input.files` with all files recursively; the JS only needs to filter by extension.
- **Browser support?** `webkitGetAsEntry` and `webkitdirectory` are supported in Chrome, Firefox 50+, Edge, and Safari 11.1+. Sufficient for a demo tool.

### Deferred to Implementation

- **`webkitGetAsEntry` entry limits on very deep trees**: Some browsers may have undocumented recursion depth limits. Verify with a deeply nested test folder during implementation; if hit, document the limit in a UI note.
- **Exact positioning of the two browse buttons**: Implementer decides whether they sit inside the drop zone box or just below it, following the existing visual rhythm.

## High-Level Technical Design

> *This illustrates the intended approach and is directional guidance for review, not implementation specification. The implementing agent should treat it as context, not code to reproduce.*

### Drag-and-drop folder traversal (async, paginated)

```
async function collectDcmFiles(dataTransferItems):
  entries = []
  for each item in dataTransferItems:
    entry = item.webkitGetAsEntry()   // synchronous — must happen before any await
    if entry: entries.push(entry)

  files = []
  for each entry in entries:
    await traverseEntry(entry, files)
  return files.filter(f => f.name.toLowerCase().endsWith('.dcm'))

async function traverseEntry(entry, accumulator):
  if entry.isFile:
    file = await entry.file()         // promisified
    accumulator.push(file)
  else if entry.isDirectory:
    reader = entry.createReader()
    loop:
      batch = await reader.readEntries()  // Chrome returns ≤100 per call
      if batch is empty: break
      for each child in batch:
        await traverseEntry(child, accumulator)
```

### `webkitdirectory` input (browser handles recursion)

```
folderInput.addEventListener('change', async () => {
  files = Array.from(folderInput.files)
             .filter(f => f.name.toLowerCase().endsWith('.dcm'))
  showCollectionFeedback(files.length)
  if files.length > 0: await sendFiles(files)
  folderInput.value = ''
})
```

### Count feedback

Temporarily update the drop zone inner content (the text below the icon) with "Found N files — queuing…" before `sendFiles` begins, then restore original text after dispatch.

---

## Implementation Units

- [ ] **Unit 1: Recursive traversal helper + updated drop handler**

  **Goal:** Replace the flat `e.dataTransfer.files` approach with async recursive traversal that handles both files and folders dropped together.

  **Requirements:** R1, R2, R3, R6, R7

  **Dependencies:** None

  **Files:**
  - Modify: `services/pacs_simulator/app/static/index.html`

  **Approach:**
  - Extract `webkitGetAsEntry()` entries synchronously in the `drop` handler before any `await`, storing them in a local array.
  - Write a `collectDcmFiles(items)` async helper that iterates entries, calls a recursive `traverseEntry(entry, acc)` helper, and returns a flat `File[]` filtered to `.dcm` (case-insensitive).
  - `traverseEntry` must call `reader.readEntries()` in a loop until the callback receives an empty array (Chrome pagination — max 100 entries per call).
  - After collection, show count feedback (R7) in the drop zone body text. If count is 0, show "No .dcm files found" and return early.
  - Pass collected files to the existing `sendFiles(files)` — no changes to that function.
  - Remove `dropZone.addEventListener('click', () => fileInput.click())` — this will be superseded by explicit buttons in Unit 2.

  **Patterns to follow:**
  - Existing `drop` handler in `index.html` (lines 205-209) is the replacement target
  - `sendFiles()` (lines 217-227) is called unchanged

  **Test scenarios:**
  - Happy path: drop a single `.dcm` file → `sendFiles` called with one file, count shows "Found 1 file"
  - Happy path: drop three `.dcm` files → `sendFiles` called with three files, count shows "Found 3 files"
  - Happy path: drop a folder containing five `.dcm` files → all five collected and passed to `sendFiles`
  - Happy path: drop a folder with nested subdirectories → `.dcm` files at all depths collected
  - Edge case: drop a folder with 105 `.dcm` files → all 105 collected (not 100), confirming `readEntries` loop works
  - Edge case: drop a folder containing `.dcm` and `.jpg` files → only `.dcm` files queued, `.jpg` silently ignored
  - Edge case: drop an empty folder → count is 0, drop zone shows "No .dcm files found", `sendFiles` not called
  - Edge case: drop a mix of loose `.dcm` files and a subfolder with `.dcm` files → both sources collected into one flat list
  - Edge case: `.DCM` uppercase extension → included (case-insensitive filter)

  **Verification:**
  - Dropping a folder into the drop zone shows "Found N files — queuing…" then populates the queue list with N rows
  - Dropping an empty folder shows "No .dcm files found" and the queue list is unchanged
  - Dropping a mix of files and folders produces a single combined queue

---

- [ ] **Unit 2: Browse Folder button + Browse Files button + count feedback restoration**

  **Goal:** Add a "Browse Folder" button and a visible "Browse Files" button to the drop zone, replacing the implicit click-to-browse behaviour. Wire the folder input to the traversal path.

  **Requirements:** R4, R5, R6, R7, R8

  **Dependencies:** Unit 1 (drop zone click delegation removed; count feedback pattern established)

  **Files:**
  - Modify: `services/pacs_simulator/app/static/index.html`

  **Approach:**
  - Update drop zone hint text to "Drop .dcm files or a folder here" (R5).
  - Add a hidden `<input type="file" id="folder-input" webkitdirectory multiple>` (no `accept` attribute — most browsers ignore it with `webkitdirectory`).
  - Add two visible buttons inside or below the drop zone using existing `.btn.btn-slate` class: "Browse Files" (triggers `#file-input`) and "Browse Folder" (triggers `#folder-input`).
  - Wire the `#folder-input` `change` handler: collect `Array.from(folderInput.files)`, filter `.dcm` (case-insensitive), show count feedback, call `sendFiles()`, reset input.
  - The existing `#file-input` change handler (lines 210-215) is unchanged.
  - Count feedback helper: a small function that temporarily overwrites the drop zone subtext with "Found N files — queuing…" for 2 seconds, then restores the original text. Reuse this from Unit 1's drop handler too.

  **Patterns to follow:**
  - Hidden `<input id="file-input">` + change handler (lines 66, 210-215) — clone for folder input
  - `.btn.btn-slate` class for the browse buttons
  - `escHtml()` for any filename rendering

  **Test scenarios:**
  - Happy path: click "Browse Files" → OS file picker opens with multi-select; selected `.dcm` files appear in queue
  - Happy path: click "Browse Folder" → OS folder picker opens; `.dcm` files inside selected folder appear in queue
  - Edge case: select a folder with no `.dcm` files via Browse Folder → drop zone shows "No .dcm files found"
  - Edge case: select a folder with mixed file types → only `.dcm` files queued
  - Happy path: drop zone still accepts drag-and-drop (Unit 1 path) after buttons are added
  - Regression: existing queue polling and studies panel are unaffected

  **Verification:**
  - Two buttons visible in the drop zone: "Browse Files" and "Browse Folder"
  - Clicking "Browse Folder" and selecting a folder queues all `.dcm` files inside it
  - "Browse Files" still opens a file picker for individual `.dcm` selection
  - Drop zone text reads "Drop .dcm files or a folder here"

---

## System-Wide Impact

- **Interaction graph:** Only `index.html` changes. The Flask routes, queue worker, and gateway proxy are untouched.
- **Error propagation:** Network errors in `sendFiles` are already caught per-file; folder traversal errors (e.g. permission denied on an entry) should be caught per-entry and logged to `console.error` without blocking the rest of the batch.
- **State lifecycle risks:** `folderInput.value = ''` must be reset after each use so re-selecting the same folder triggers the `change` event again.
- **API surface parity:** None — this is UI-only.
- **Unchanged invariants:** `/api/send`, `/api/queue`, `/api/studies`, all Python queue and auth logic — none of these change.

## Risks & Dependencies

| Risk | Mitigation |
|------|------------|
| `readEntries()` 100-entry Chrome limit silently truncates large folders | Loop until empty array is returned — explicitly called out in traversal design |
| `webkitGetAsEntry()` called after an `await` loses the DataTransfer reference | Extract all entries synchronously at the top of the drop handler before any async work |
| `webkitdirectory` includes hidden/system files on some browsers | `.dcm` extension filter catches this; non-`.dcm` files are silently discarded |
| Button clicks bubble up to drop zone click handler | The existing `dropZone.click → fileInput.click` delegation is removed in Unit 1, eliminating the conflict |

## Sources & References

- **Origin document:** [docs/brainstorms/2026-04-01-pacs-simulator-folder-upload-requirements.md](../brainstorms/2026-04-01-pacs-simulator-folder-upload-requirements.md)
- Related code: `services/pacs_simulator/app/static/index.html` (drop handler, file input, sendFiles)
- MDN: FileSystem API — `FileSystemDirectoryReader.readEntries()` pagination behaviour
