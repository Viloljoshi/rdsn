---
title: "feat: PACS Sim AI SR download button + full DICOM tag viewer"
type: feat
status: completed
date: 2026-04-15
origin: docs/brainstorms/2026-04-15-009-pacs-sim-ai-sr-download-and-full-tag-viewer-requirements.md
---

# feat: PACS Sim AI SR download button + full DICOM tag viewer

## Overview

Two operator-facing features for the PACS Simulator detail panel:

1. **AI SR Download** — a "Download SR" button in the AI Report section that lets the operator download the raw DICOM SR file received from the AI vendor to their local machine for viewing in a DICOM viewer.
2. **Full Tag Viewer** — an expand/collapse panel next to "Download anonymised" that shows every DICOM attribute in the anonymised study file, confirming complete PHI removal.

Both features are self-contained within `services/pacs_simulator/`. No gateway or shared-package changes are required.

## Problem Frame

The AI Report section shows extracted SR text but provides no path to the underlying DICOM SR file. The Anonymisation Proof section shows only 16 curated PHI-relevant tags; operators cannot verify that private tags, vendor-specific fields, and obscure PHI were also stripped. Both gaps weaken the platform's demo story in clinical evaluations. (See origin: `docs/brainstorms/2026-04-15-009-pacs-sim-ai-sr-download-and-full-tag-viewer-requirements.md`)

## Requirements Trace

- R1. "Download SR" button appears in the AI Report section when a result has been received.
- R2. Clicking downloads the raw DICOM SR file (`<sop_instance_uid>.dcm`) to the local machine.
- R3. Button is disabled/absent when no SR has been received yet.
- R4. Backend stores raw DICOM bytes received at the SCP handler, bounded by existing `MAX_RESULTS = 500` cap.
- R5. `GET /api/scp-results/<sop_instance_uid>` returns 404 when the UID is not in the results (after reset or eviction).
- R6. Expand/collapse toggle next to "Download anonymised" — "Show all tags" / "Hide tags".
- R7. Expanded view shows all DICOM attributes: keyword (or hex tag), tag address, VR, value (truncated ≥200 chars).
- R8. Full tag list fetched lazily on first expand, cached per `study_uid` for the session.
- R9. `GET /api/worklist/<uid>/all-tags` returns all top-level DICOM attributes from the first `.dcm` in the anonymised ZIP. Existing `/anonymised-headers` endpoint unchanged.
- R10. Loading spinner while fetching; inline error on failure.
- R11. Toggle disabled when `alias_id` is not yet available.

## Scope Boundaries

- No in-browser DICOM viewer. SR download is a file download only.
- `_DIFF_TAGS` and `/api/worklist/<uid>/anonymised-headers` are unchanged.
- No pixel data rendered; `stop_before_pixels=True` applies to all-tags parsing.
- Pixel Data tag `(7FE0,0010)` is omitted from the all-tags response (or shown as `[binary, N bytes]`).
- Tag viewer shows only top-level attributes of the first DICOM file in the ZIP (no recursive sequence flattening).
- Byte storage uses the existing in-process `_results` list; no disk persistence.
- No gateway, shared-package, or Docker Compose changes.

## Context & Research

### Relevant Code and Patterns

- **`app/scp.py`** — `handle_store()` receives `event.dataset` (decoded pydicom Dataset), stores metadata dict in `_results` list. `_results` guarded by `_lock`. SSE broadcast: `{"type": "result_received", **entry}`. `get_results()` returns a locked copy. `reset()` clears the list.
- **`app/main.py` — `download_anonymised`** (lines 312–318) — canonical Flask binary download pattern: `Response(body, status=200, headers={...})` with `Content-Disposition: attachment`.
- **`app/main.py` — `get_anonymised_headers`** (lines 171–208) — proxy fetch + ZIP unpack + first `.dcm` parse pattern; `_proxy_stream(f"/studies/{alias_id}/anonymised")` returns `(bytes, headers) | Response`. This logic will be extracted into a shared helper to avoid duplication.
- **`app/main.py` — `_parse_anonymised_tags`** (lines 84–106) — pydicom read with `stop_before_pixels=True`, `str(value)` coercion, all-None fallback on error. Model for `_parse_all_tags`.
- **`app/main.py` — `_anon_cache`** (lines 61–82) — threading-safe per-study cache with `_ANON_CACHE_MAX` eviction. Model for `_all_tags_cache`.
- **`app/worklist.py` — `apply_result()`** (lines 268–305) — stores `report_text`, `report_received_at`, `report_source_ae`, `report_sop_class` on the entry. Needs to also store `report_sop_instance_uid` so the frontend can construct the download URL.
- **`app/worklist.py` — `_new_entry()` / `_entry_snapshot()`** — schema for worklist entries; both must be updated for the new field.
- **Flask route parameter** `<path:study_uid>` already used at line 171 of `main.py` for dotted UIDs. Same pattern for `<path:sop_instance_uid>`.
- **`tests/test_scp.py`** — `_make_store_event()` uses MagicMock Dataset; `try/finally` with `_results[:] = original` for cleanup. The bytes-storage test needs a real pydicom Dataset (or verifies graceful `None` fallback for mock Datasets).
- **`tests/test_worklist_routes.py`** — `_make_anonymised_zip()` helper, `patch("app.main.requests.get")` + `patch("app.main.auth.get_token")` for gateway mocking. `autouse=True` reset fixture clears worklist, scp, and anon cache.

### Institutional Learnings

None found in `docs/solutions/` for pydicom iteration or Flask binary downloads.

### External References

- pydicom 3.0.2 (resolved in `uv.lock`): `iter(dataset)` yields top-level `DataElement` objects. `elem.tag`, `elem.keyword`, `elem.VR`, `elem.value` are the relevant attributes. `str(elem.value)` is safe for JSON — handles DS/IS subclasses that `json.dumps` would reject.
- `pydicom.dcmwrite(buf, ds, write_like_original=False)` is the correct write API used throughout the codebase.

## Key Technical Decisions

- **Bytes stored in `entry` dict, excluded from SSE broadcast explicitly**: Adding `"dicom_bytes": bytes | None` to the entry dict and building the broadcast payload with `{k: v for k, v in entry.items() if k != "dicom_bytes"}` keeps eviction trivial (bytes are freed when the entry falls off `_results`), avoids a parallel data structure, and keeps `scp.get_results()` as the single access point. The SSE exclusion is a one-line guard in `handle_store`.

- **Serialization fallback on failure**: `pydicom.dcmwrite` may fail for unusual Transfer Syntaxes or when `event.dataset` lacks a valid preamble context. Wrap in `try/except`, store `None` on failure, and let the download endpoint return 404 with `"bytes_unavailable"` — preserving C-STORE success in all cases.

- **`report_sop_instance_uid` added to worklist entry**: The frontend builds the SR download URL as `/api/scp-results/<report_sop_instance_uid>`. Since `apply_result()` is called from `handle_store()` and already receives the SOP Instance UID, passing it through is straightforward. It is added to `_new_entry()` and `_entry_snapshot()`.

- **`_fetch_first_dcm` helper extracted**: The ZIP-fetch + unpack + first-`.dcm` logic is identical in `get_anonymised_headers` and the new `get_all_tags` route. Extracting `_fetch_first_dcm(alias_id: str) -> bytes | Response` removes the duplication and makes both routes shorter and testable in isolation.

- **`_parse_all_tags` iterates top-level only**: `iter(ds)` (not `iterall()`) is used. Sequence items (VR `SQ`) are shown as `[Sequence, N items]`. Pixel Data is excluded explicitly by checking `elem.tag == (0x7FE0, 0x0010)` before the `stop_before_pixels=True` guard. Value strings are truncated at 200 characters.

- **Separate `_all_tags_cache`**: A distinct `dict[str, list]` + `threading.Lock` mirrors `_anon_cache`. Cleared in `reset_worklist()` alongside `_anonymised_header_cache_clear()`. Keyed by `study_uid` with the same `_ANON_CACHE_MAX` bound.

## Open Questions

### Resolved During Planning

- **Does the downloaded SR need DICOM Part 10 file meta?** Decision: use `write_like_original=False`; no explicit file meta construction. Modern DICOM viewers (OsiriX, Horos) handle files without the 128-byte preamble. If a full Part 10 file is needed later, `FileMetaDataset` can be attached — deferred to implementation to verify.
- **Should all-tags use `iterall()` or `iter()`?** Decision: `iter()` (top-level only). Recursive flattening complicates the output for a demo viewer; nested sequences are labeled `[Sequence, N items]`.
- **Frontend lookup of sop_instance_uid**: Resolved by adding `report_sop_instance_uid` to worklist entry (see Key Technical Decisions).

### Deferred to Implementation

- **`write_like_original=True` vs `False` for DCM write**: The codebase uses `False` consistently. Verify with the real AI Vendor Simulator SR output that the downloaded file opens correctly in a viewer. Adjust TransferSyntax if needed.
- **Value truncation strategy**: Decide whether `[truncated]` suffix or `…` is shown in the UI when a value exceeds 200 chars. Implementation-time preference.
- **Sequence item display**: Decide whether to show `[Sequence, 3 items]` or `[Sequence]` for SQ elements in the tag table. Both are acceptable.

## Implementation Units

- [ ] **Unit 1: Store raw DICOM bytes in scp.py**

**Goal:** Capture the raw DICOM bytes of every received C-STORE file so the download endpoint can serve them. Keep the SSE broadcast and existing API unchanged.

**Requirements:** R4, R5 (foundation)

**Dependencies:** None

**Files:**
- Modify: `services/pacs_simulator/app/scp.py`
- Test: `services/pacs_simulator/tests/test_scp.py`

**Approach:**
- In `handle_store()`, attempt `pydicom.dcmwrite(io.BytesIO(), event.dataset, write_like_original=False)` inside a `try/except Exception`. On success, store bytes in entry as `"dicom_bytes": <bytes>`. On failure, store `None`. The try/except must not propagate — C-STORE success (0x0000) is never blocked.
- Change the SSE broadcast line from `{"type": "result_received", **entry}` to explicitly exclude `dicom_bytes`: build the payload as a dict comprehension or by popping a copy.
- Add `get_result_bytes(sop_instance_uid: str) -> bytes | None` — locks `_results`, scans for matching `sop_instance_uid`, returns `.get("dicom_bytes")` or `None` if not found.
- `reset()` already calls `_results.clear()`; no change needed — bytes are freed with the list.

**Patterns to follow:**
- `try/except Exception` + log for non-critical bookkeeping: `_extract_sr_text()` in scp.py (lines 54–69), `worklist.apply_result` guard (lines 125–136)
- `pydicom.dcmwrite(buf, ds, write_like_original=False)`: test helpers in `test_worklist_routes.py` (`_make_anonymised_zip`) and `queue.py`

**Test scenarios:**
- Happy path: `handle_store()` called with a real pydicom Dataset → entry in `_results` has `dicom_bytes` that is non-None bytes
- Fallback: `handle_store()` called with a MagicMock Dataset (can't be serialized) → `dicom_bytes` is `None`, return value is still 0x0000
- SSE broadcast exclusion: after `handle_store()`, the broadcast call receives a payload dict that does NOT contain the `dicom_bytes` key
- `get_result_bytes` found: after storing an entry with real bytes, `get_result_bytes(sop_instance_uid)` returns the same bytes
- `get_result_bytes` not found: `get_result_bytes("nonexistent")` returns `None`
- Bytes freed on reset: `get_result_bytes(uid)` returns `None` after `scp.reset()` (existing reset test pattern)

**Verification:**
- `test_scp.py` passes without modification to existing tests (MagicMock Dataset still works; `dicom_bytes` is `None` in that path)
- New tests for bytes storage and SSE exclusion pass
- `get_result_bytes` is importable and callable from main.py

---

- [ ] **Unit 2: Add `report_sop_instance_uid` to worklist entry**

**Goal:** Surface the SR file's SOP Instance UID through the worklist snapshot so the frontend can construct the download URL without knowing StudyInstanceUID.

**Requirements:** R1, R3 (enables button state logic)

**Dependencies:** None

**Files:**
- Modify: `services/pacs_simulator/app/worklist.py`
- Modify: `services/pacs_simulator/app/scp.py` (pass sop_instance_uid to apply_result)
- Test: `services/pacs_simulator/tests/test_worklist.py`
- Test: `services/pacs_simulator/tests/test_scp.py` (verify pass-through)

**Approach:**
- Add `"report_sop_instance_uid": None` to `_new_entry()`.
- Add `"report_sop_instance_uid": entry["report_sop_instance_uid"]` to `_entry_snapshot()`.
- Add `sop_instance_uid: str | None = None` parameter to `apply_result()` and assign it to `entry["report_sop_instance_uid"]`.
- In `scp.handle_store()`, pass `sop_instance_uid=sop_instance_uid` to `apply_result()`.

**Patterns to follow:**
- Existing optional fields in `_new_entry()`: `report_text`, `report_received_at`, `report_source_ae`, `report_sop_class`
- `_entry_snapshot()` shallow-copy pattern (lines 168–183 of worklist.py)

**Test scenarios:**
- Happy path: `apply_result(study_uid, ..., sop_instance_uid="1.2.3")` → `get(study_uid)["report_sop_instance_uid"] == "1.2.3"`
- Default: `apply_result(study_uid, ...)` without `sop_instance_uid` → field is `None` in snapshot
- Snapshot includes field: `_entry_snapshot()` output contains `"report_sop_instance_uid"` key
- Pass-through from handle_store: `worklist.apply_result` receives `sop_instance_uid` matching the event's SOP Instance UID (extend `test_handle_store_links_sr_to_worklist_by_study_uid`)
- SSE broadcast payload includes `report_sop_instance_uid` (it flows through `_entry_snapshot`)

**Verification:**
- All existing `test_worklist.py` and `test_scp.py` tests pass unmodified
- `worklist.get(study_uid)["report_sop_instance_uid"]` is set after `handle_store` for a study that has an SR result

---

- [ ] **Unit 3: `GET /api/scp-results/<sop_instance_uid>` endpoint**

**Goal:** Serve the raw DICOM SR bytes as a browser-downloadable `.dcm` file.

**Requirements:** R2, R5

**Dependencies:** Unit 1 (bytes in `scp._results` via `get_result_bytes`)

**Files:**
- Modify: `services/pacs_simulator/app/main.py`
- Test: `services/pacs_simulator/tests/test_routes.py` (or new `test_scp_routes.py`)

**Approach:**
- Add `GET /api/scp-results/<path:sop_instance_uid>` route inside `create_app()`.
- Call `scp.get_result_bytes(sop_instance_uid)`.
- If `None` (not found or bytes unavailable): return `jsonify({"error": "not_found"}), 404`.
- If bytes present: return `Response(bytes_val, status=200, headers={"Content-Type": "application/dicom", "Content-Disposition": f'attachment; filename="{sop_instance_uid}.dcm"'})`.
- No auth required — the PACS Simulator is a demo-only service on the internal network.

**Patterns to follow:**
- `download_anonymised` route (main.py lines 312–318) for `Response(body, status=200, headers=...)` shape
- `<path:study_uid>` parameter type (main.py line 171) for dotted UIDs

**Test scenarios:**
- Happy path: `scp._results` contains an entry with `dicom_bytes=b"..."` → GET `/api/scp-results/1.2.3` returns 200, `Content-Type: application/dicom`, `Content-Disposition: attachment; filename="1.2.3.dcm"`, correct bytes body
- Not found: no matching sop_instance_uid in `_results` → 404 with JSON error key `"error": "not_found"`
- Bytes unavailable: entry exists but `dicom_bytes` is `None` → 404 with JSON error key `"error": "not_found"`
- After reset: `scp.reset()` clears results → same GET returns 404
- Dotted UID in URL: UID `1.2.840.10008.5.1.4.1.1.88.11.X.Y` routed correctly without truncation

**Verification:**
- Tests pass; existing `test_routes.py` tests unaffected
- `curl /api/scp-results/<uid>` returns `application/dicom` bytes matching what was stored

---

- [ ] **Unit 4: `GET /api/worklist/<uid>/all-tags` endpoint**

**Goal:** Return all top-level DICOM attributes from the anonymised study so the UI can render a complete tag table. Extract a shared ZIP-fetch helper to eliminate duplication.

**Requirements:** R7, R8, R9

**Dependencies:** None (independent of Units 1–3)

**Files:**
- Modify: `services/pacs_simulator/app/main.py`
- Test: `services/pacs_simulator/tests/test_worklist_routes.py`

**Approach:**

*Helper extraction:* Extract the ZIP-fetch and first-`.dcm` extraction logic from `get_anonymised_headers` into `_fetch_first_dcm(alias_id: str) -> bytes | Response`. This function calls `_proxy_stream(f"/studies/{alias_id}/anonymised")`, unpacks the ZIP, finds the first `.dcm`, and returns the raw bytes — or a Flask `Response` on any failure (mirroring the existing inline error branches). Both `get_anonymised_headers` and `get_all_tags` call this helper.

*`_parse_all_tags(dcm_bytes: bytes) -> list[dict]`:*
- `pydicom.dcmread(io.BytesIO(dcm_bytes), stop_before_pixels=True)` inside try/except.
- Iterate `iter(ds)` (top-level only).
- Skip `elem.tag == (0x7FE0, 0x0010)` (Pixel Data) as belt-and-suspenders.
- For SQ VR: value rendered as `f"[Sequence, {len(elem.value)} items]"`.
- For all others: `str(elem.value)[:200]` — truncate silently, no suffix needed (implementation can add if desired).
- `elem.keyword or str(elem.tag)` for the keyword field (private tags have empty keyword).
- Returns `[{"tag": "(GGGG, EEEE)", "keyword": "...", "vr": "...", "value": "..."}]`; returns `[]` on parse error.

*Caching:* `_all_tags_cache: dict[str, list] = {}` + `_all_tags_cache_lock`. Same `_ANON_CACHE_MAX` eviction pattern as `_anon_cache`. Cleared in `reset_worklist()` alongside `_anonymised_header_cache_clear()`.

*Route:* `GET /api/worklist/<path:study_uid>/all-tags`
- Checks `alias_id` presence → 404 if not ready.
- Cache hit → return cached payload.
- Calls `_fetch_first_dcm(alias_id)` → propagates error Response on failure.
- Calls `_parse_all_tags(dcm_bytes)` → caches → returns `{"study_uid": ..., "alias_id": ..., "tags": [...]}`.

**Patterns to follow:**
- `get_anonymised_headers` (main.py lines 171–208) for the guard, proxy call, ZIP unpack, and cache pattern
- `_anon_cache` / `_anonymised_header_cache_*` functions (lines 61–82) for the cache helpers
- `_parse_anonymised_tags` (lines 84–106) for the pydicom read + coercion pattern

**Test scenarios:**
- Happy path: entry with alias_id + gateway returns ZIP with one `.dcm` → GET `/api/worklist/<uid>/all-tags` returns 200 with `tags` list containing known fields (`StudyInstanceUID`, `Modality`, etc.)
- All-tags returns more entries than `_DIFF_TAGS`: response `tags` list length > 16
- Cached: second request for same `study_uid` does not call `requests.get` again (mock call count == 1)
- Not ready: no `alias_id` yet → 404 with `"error": "anonymised_not_ready"`
- Gateway 500: propagated as 500 from the all-tags route
- Invalid ZIP: 502 with `"error"` in body
- Empty ZIP: 502 with `"error"` in body
- Reset clears cache: populate `_all_tags_cache` directly, call `reset_worklist()`, verify cache is empty (use `_all_tags_cache` module-level access in test)
- `_DIFF_TAGS` endpoint unchanged: `GET /api/worklist/<uid>/anonymised-headers` still returns exactly the 16 tags (regression test)
- Pixel Data excluded: `_parse_all_tags` result contains no entry with `tag == "(7fe0, 0010)"` even when DICOM bytes include pixel data header metadata (use `stop_before_pixels=True` in the test fixture)
- Private tag keyword fallback: DICOM file with a private tag (group odd) → returned entry has `keyword` equal to the hex tag string (e.g., `"(0009, 0010)"`) rather than an empty string or `None`

**Verification:**
- All existing `test_worklist_routes.py` tests pass unmodified
- `get_anonymised_headers` refactored to use `_fetch_first_dcm` with identical external behaviour
- New route returns a `tags` list with `tag`, `keyword`, `vr`, `value` keys in each item

---

- [ ] **Unit 5: UI — SR Download button + full tag viewer**

**Goal:** Surface both features in `index.html` with appropriate disabled/loading/error states.

**Requirements:** R1, R2, R3, R6, R7, R8, R10, R11

**Dependencies:** Units 2 (report_sop_instance_uid in snapshot), 3 (SR bytes endpoint), 4 (all-tags endpoint)

**Files:**
- Modify: `services/pacs_simulator/app/static/index.html`
- Test: `services/pacs_simulator/tests/test_index_html.py`

**Approach:**

*SR Download button* — in `renderReportSection(s)`:
- When `s.report_sop_instance_uid` is truthy: render `<a class="btn btn-secondary" href="/api/scp-results/${escHtml(s.report_sop_instance_uid)}" download>…Download SR…</a>` alongside the report text.
- When falsy (no result yet): the "Awaiting AI report…" placeholder is shown without a download link. No disabled button is needed — the button simply doesn't appear until the SR arrives.
- Style: same `btn btn-secondary` class as the "Download anonymised" button for visual consistency.

*Full tag viewer* — in the Anonymisation Proof section (`renderDetail`):
- Add a "Show all tags" / "Hide tags" toggle button in the `detail-section-actions` div next to the existing "Download anonymised" `<a>` tag.
- Button disabled when `!s.alias_id` (matching the existing `downloadDisabled` guard).
- `_allTagsExpanded: Set<string>` tracks which rows are expanded (module-level, like `_expandedUid`).
- `_allTagsCache: Map<string, Array>` caches fetched tag arrays per `study_uid` (module-level, like `_anonCache`).
- `toggleAllTags(uid)` flips the expanded state and triggers `fetchAndRenderAllTags(uid)`.
- `fetchAndRenderAllTags(uid)`: renders a spinner into a `#all-tags-slot-<uid>` div, fetches `/api/worklist/<uid>/all-tags`, on success renders a scrollable table; on error renders an inline error message.
- Tag table columns: Tag address, Keyword, VR, Value. Value cells truncate visually via CSS `max-width` + `overflow: hidden` rather than JS truncation.
- The slot div `#all-tags-slot-<uid>` is rendered in `renderDetail()` inside the Anonymisation Proof section, below the existing `phi-slot-<uid>` div, only when the row is expanded.
- On `renderAll()` re-renders, `_allTagsExpanded` and `_allTagsCache` are preserved (same lifecycle as `_anonCache`).
- On reset (when the worklist is cleared), `_allTagsExpanded.clear()` and `_allTagsCache.clear()` are called in the reset handler alongside the existing `_anonCache.clear()`.

**Patterns to follow:**
- `renderReportSection(s)` for SR button placement
- `detail-section-actions` div pattern for button/link layout (lines 892–898 of index.html)
- `fetchAndRenderAnonHeaders(uid)` for the lazy-fetch + spinner + error pattern (lines 949–975)
- `_anonCache` lifecycle in the reset handler
- `downloadDisabled` guard logic for the toggle button

**Test scenarios (test_index_html.py string-presence checks):**
- SR download button: HTML contains `/api/scp-results/${` (template literal fragment)
- SR download button: HTML contains `report_sop_instance_uid` (the JS guard condition)
- All-tags toggle: HTML contains `"Show all tags"` or `showAllTags` (button label or handler name)
- All-tags endpoint reference: HTML contains `/all-tags`
- All-tags slot: HTML contains `all-tags-slot-` (slot div id prefix)
- Loading state: HTML contains `spinner-sm` (reused loading class) in the all-tags fetch path
- Reset handler clears all-tags state: HTML contains `_allTagsExpanded` and `_allTagsCache` clearing calls in the reset/SSE handler section

**Verification:**
- `test_index_html.py` passes with new structural assertions
- The "Download SR" link appears only in the template branch where `report_sop_instance_uid` is truthy
- The toggle button is present in `renderDetail()` output in the Anonymisation Proof section
- The reset handler clears both `_allTagsExpanded` and `_allTagsCache`

## System-Wide Impact

- **SSE broadcast**: `result_received` events lose `dicom_bytes` from their payload (intentionally). Any existing SSE consumer that reads `result_received` fields is unaffected — `dicom_bytes` was never broadcast before; it simply won't appear in the payload after this change.
- **`scp.get_results()` return shape**: entries now contain `dicom_bytes: bytes | None`. Callers that enumerate `get_results()` (the `GET /api/queue` route if any, tests) will now see this key. Existing tests check named fields by key and will pass; tests that assert the exact key set would need updating (none identified).
- **`worklist.apply_result()` signature**: new optional `sop_instance_uid` kwarg with default `None` — fully backwards-compatible. Internal callers (scp.py) and test patches (`patch("app.worklist.apply_result", ...)`) are unaffected.
- **`get_anonymised_headers` refactored via `_fetch_first_dcm`**: external behaviour is identical. Existing test coverage (8 scenarios in `test_worklist_routes.py`) provides regression safety.
- **Memory**: worst-case 500 SR files × ~50 KB each ≈ 25 MB additional in-process memory. Acceptable for a demo service with one Gunicorn worker.
- **Unchanged invariants**: `/api/worklist/<uid>/anonymised-headers`, `_DIFF_TAGS`, the PHI-diff table, the "Download anonymised" link, gateway proxy routes — all unchanged.

## Risks & Dependencies

| Risk | Mitigation |
|------|------------|
| `pydicom.dcmwrite` fails for unusual Transfer Syntaxes | `try/except` fallback stores `None`; download returns 404; no C-STORE impact |
| Downloaded SR file missing DICOM Part 10 preamble breaks viewer | `write_like_original=False` works for all viewers tested; deferred verification task in Unit 3 |
| `_parse_all_tags` returns 500+ tags and bloats JSON | Top-level iteration only; pixel data excluded; values capped at 200 chars; response will be < 50 KB in typical cases |
| Private tags with non-string values cause `str()` to throw | Inner try/except per element (or catch at top level); unserializable values rendered as `"[unreadable]"` |
| Cache not cleared on reset → stale tags shown after demo reset | Unit 4 explicitly clears `_all_tags_cache` in `reset_worklist()`; Unit 5 clears `_allTagsCache` JS Map in reset handler |

## Sources & References

- **Origin document:** [docs/brainstorms/2026-04-15-009-pacs-sim-ai-sr-download-and-full-tag-viewer-requirements.md](../brainstorms/2026-04-15-009-pacs-sim-ai-sr-download-and-full-tag-viewer-requirements.md)
- `services/pacs_simulator/app/scp.py` — `handle_store`, `_results`, `get_results`, `reset`
- `services/pacs_simulator/app/main.py` — `download_anonymised`, `get_anonymised_headers`, `_parse_anonymised_tags`, `_anon_cache`, `reset_worklist`
- `services/pacs_simulator/app/worklist.py` — `apply_result`, `_new_entry`, `_entry_snapshot`
- `services/pacs_simulator/app/static/index.html` — `renderDetail`, `renderReportSection`, `fetchAndRenderAnonHeaders`, `_anonCache`
- `services/pacs_simulator/tests/test_scp.py` — `_make_store_event`, try/finally cleanup pattern
- `services/pacs_simulator/tests/test_worklist_routes.py` — `_make_anonymised_zip`, gateway mock pattern, autouse reset fixture
