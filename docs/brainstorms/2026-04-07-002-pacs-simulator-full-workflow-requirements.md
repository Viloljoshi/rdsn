---
date: 2026-04-07
topic: pacs-simulator-full-workflow
---

# PACS Simulator — Complete End-to-End Workflow

## Problem Frame

The PACS Simulator demo client does not expose the final step of the restore workflow. After a study reaches `restored` status the UI shows only a "↓ Anonymised" download button — there is no way to download the restored (re-identified) DICOM file. The complete workflow a demo user needs to walk through is:

1. Send study via C-STORE ✅
2. Watch it move through anonymisation in real time ✅
3. Download the anonymised file ✅
4. Send it back for restoration ✅
5. Download the restored file ❌ ← missing

## Requirements

**Proxy Endpoint**
- R1. The simulator adds a server-side proxy route `GET /api/studies/<alias_id>/restored` that streams the response from the gateway's `GET /studies/{alias_id}/restored` endpoint, preserving the `Content-Disposition` and `Content-Type` headers.
- R2. The proxy uses the same authenticated gateway session as all other simulator proxy routes.

**Study Table UI**
- R3. When a study is in `restored` status the Actions column shows two download buttons side by side: `↓ Anonymised` and `↓ Restored`.
- R4. The `↓ Restored` button links to `/api/studies/<alias_id>/restored` with a `download` attribute so the browser saves it as a file.
- R5. The existing `↓ Anonymised` button remains visible alongside `↓ Restored` when status is `restored`, allowing the user to compare both files.

## Success Criteria

- A user can walk the full loop end-to-end in the simulator UI without leaving the page: send → anonymised → download anonymised → send back → restored → download restored.
- Both download buttons are visible and functional when status is `restored`.

## Scope Boundaries

- No change to the restore trigger logic — the existing "Send Back →" button and `/api/studies/<alias_id>/restore` proxy are unchanged.
- No upload form for externally-processed files — the simulator always uses the gateway's own anonymised output as the restore input.
- No bulk download or batch operations.
- No study detail page or metadata viewer.

## Key Decisions

- **Both buttons at `restored` status**: Keeps anonymised accessible alongside restored for side-by-side comparison in a demo context.
- **Server-side proxy (not direct browser call to gateway)**: Consistent with all other simulator API calls; the browser never talks to the gateway directly.

## Next Steps

→ `/ce:plan` for structured implementation planning
