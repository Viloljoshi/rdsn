---
date: 2026-04-01
topic: pacs-simulator-folder-upload
---

# PACS Simulator — Folder Upload Support

## Problem Frame

The current PACS Simulator drop zone accepts individual `.dcm` files. Real DICOM studies arrive as folders (e.g. a study exported from a scanner ships as `StudyA/series1/*.dcm`). Requiring the presenter to manually select individual files is friction during a demo. This change lets them drop an entire study folder — or click a dedicated button to browse by folder — and have all `.dcm` files inside collected and queued automatically.

## Requirements

**Drop Zone**
- R1. The drop zone accepts both dropped files and dropped folders (drag-and-drop).
- R2. When a folder is dropped, the browser traverses it recursively and collects every `.dcm` file found at any depth. Non-`.dcm` files are silently ignored.
- R3. When a mix of files and folders is dropped at once, both are handled: loose files are added directly, folders are traversed. The result is a single flat list of `.dcm` files queued in one operation.

**Browse Entry Points**
- R4. The drop zone shows two browse buttons: **Browse Files** (opens a standard file picker, allows multi-select of `.dcm` files — existing behavior) and **Browse Folder** (opens a folder picker, triggers recursive `.dcm` traversal of the selected folder).
- R5. The drop zone hint text updates to: "Drop .dcm files or a folder here".

**Queue & Filtering**
- R6. Only files with a `.dcm` extension (case-insensitive) are added to the send queue, whether sourced from a folder traversal or a direct drop.
- R7. After collection, the count of files found is briefly shown in the drop zone (e.g. "Found 14 files — queuing…") before the queue list updates. If zero `.dcm` files are found, show a brief "No .dcm files found" message.
- R8. Individual per-file queue status rows and all existing send/queue behaviour are unchanged.

## Success Criteria

- Presenter can drag an entire study folder onto the drop zone and see all `.dcm` files inside appear in the send queue without any manual file selection.
- Presenter can click **Browse Folder**, select a directory, and get the same result.
- Dropping a folder that contains no `.dcm` files shows a clear "No .dcm files found" message rather than silently doing nothing.

## Scope Boundaries

- No folder structure or hierarchy is preserved in the queue — files are displayed and sent as a flat list.
- No progress indicator specific to folder traversal (the existing per-file queue rows cover progress once queuing begins).
- No support for `.dcm` files inside `.zip` archives.
- Backend (`/api/send`) is unchanged — folder traversal is handled entirely in the browser.

## Key Decisions

- **Two browse buttons, not one toggle**: Keeps both modes available at all times; avoids mode confusion for the presenter mid-demo.
- **Recursive traversal via `webkitGetAsEntry()` API**: Supported in all modern browsers (Chrome, Firefox, Safari, Edge); covers nested subdirectories without server-side involvement.
- **Client-side `.dcm` filter, not server-side**: Keeps the backend unchanged; avoids uploading irrelevant files (thumbnails, DICOMDIR metadata files, etc.) over the network.

## Outstanding Questions

### Deferred to Planning
- [Affects R2][Technical] `webkitGetAsEntry()` returns async `FileEntry`/`DirectoryEntry` objects — confirm the recursive traversal promise pattern works correctly for deeply nested folders and large file counts without hitting browser entry limits.
- [Affects R4][Technical] `webkitdirectory` on the folder input causes some browsers to include system/hidden files — verify filter is applied after collection, not before.

## Next Steps
→ `/ce:plan` for structured implementation planning
