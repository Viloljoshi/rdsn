"""Smoke tests for the static index.html worklist UI.

We don't run JS in tests — these checks confirm the structural anchors that
backend routes and SSE handlers depend on are present in the served page.
"""

import os
from pathlib import Path

import pytest

os.environ.setdefault("ADMIN_PASSWORD", "test-password")
os.environ.setdefault("PACS_SCP_AUTOSTART", "0")


@pytest.fixture()
def client():
    from app.main import create_app
    application = create_app()
    application.config["TESTING"] = True
    return application.test_client()


def _index_html() -> str:
    here = Path(__file__).resolve().parent.parent
    return (here / "app" / "static" / "index.html").read_text()


# ── Toolbar present ─────────────────────────────────────────────────────────


def test_toolbar_buttons_present():
    html = _index_html()
    assert 'id="btn-send-study"' in html
    assert 'id="btn-refresh"' in html
    assert 'id="btn-reset-demo"' in html
    assert 'id="study-count"' in html


# ── Worklist table present ──────────────────────────────────────────────────


def test_worklist_table_header_columns_present():
    html = _index_html()
    # Stripped down — just check the labels exist somewhere in the table head
    for col in [">Patient<", ">Accession<", ">Study Date<", ">Modality<",
                ">Files<", ">Sent<", ">Anon<", ">AI<", ">Result<", ">Updated<"]:
        assert col in html, f"missing column {col!r}"
    assert 'id="worklist-tbody"' in html


def test_empty_state_copy_present():
    html = _index_html()
    assert "No studies yet" in html
    assert "Send Study" in html


# ── Drop zone preserved (must keep 2026-04-15-001 fixes in scope) ───────────


def test_drop_zone_markup_preserved():
    html = _index_html()
    assert 'id="drop-wrapper"' in html
    assert 'id="drop-zone"' in html
    assert 'id="browse-files-btn"' in html
    assert 'id="browse-folder-btn"' in html
    assert 'id="file-input"' in html
    assert 'id="folder-input"' in html
    # CSS guard from 2026-04-15-001 — pointer-events: none on the ::before pseudo
    assert "pointer-events: none" in html
    # Document-level drop suppression remains
    assert "document.addEventListener('dragover'" in html
    assert "document.addEventListener('drop'" in html


def test_sse_handlers_for_worklist_update_and_result_received():
    html = _index_html()
    assert "addEventListener('worklist_update'" in html
    assert "addEventListener('result_received'" in html
    assert "EventSource('/api/events')" in html


def test_anonymised_headers_endpoint_is_called():
    """The detail panel fetches /api/worklist/<uid>/anonymised-headers."""
    html = _index_html()
    assert "/api/worklist/${encodeURIComponent(uid)}/anonymised-headers" in html


def test_reset_endpoint_wired_to_button():
    html = _index_html()
    assert "/api/worklist/reset" in html


# ── Unit 5: Batch upload ─────────────────────────────────────────────────────


def test_send_files_uses_single_formdata_not_loop():
    """sendFiles() appends all files to one FormData and calls fetch once."""
    html = _index_html()
    # The new implementation appends in a loop then calls fetch once outside the loop.
    # Guard: no sequential "new FormData()" inside any for/while loop.
    # Simple structural check: only one FormData() construction in sendFiles.
    # We locate the function body and assert single FormData construction.
    start = html.index("async function sendFiles(")
    # Find the next top-level function to bound the body.
    end = html.index("\n  async function ", start + 1) if "\n  async function " in html[start + 1:] else html.index("\n  // ──", start + 1)
    body = html[start:end]
    assert body.count("new FormData()") == 1, "sendFiles must build exactly one FormData"
    assert body.count("fetch('/api/send'") == 1, "sendFiles must call fetch exactly once"


def test_send_files_early_returns_on_empty_files():
    """sendFiles() has an early-exit guard for empty/null files."""
    html = _index_html()
    start = html.index("async function sendFiles(")
    end = html.index("\n  // ── Toolbar", start)
    body = html[start:end]
    assert "if (!files || !files.length) return" in body


# ── Unit 6: Folder-first UX ──────────────────────────────────────────────────


def test_browse_folder_btn_is_primary_and_comes_before_browse_files():
    """Browse Folder is btn-primary and precedes Browse Files in DOM order."""
    html = _index_html()
    folder_pos = html.index('id="browse-folder-btn"')
    files_pos = html.index('id="browse-files-btn"')
    assert folder_pos < files_pos, "Browse Folder must precede Browse Files in markup"
    # The Browse Folder button must carry btn-primary class.
    # Locate the <button> tag that contains browse-folder-btn.
    tag_start = html.rindex("<button", 0, folder_pos)
    tag_end = html.index(">", folder_pos)
    tag = html[tag_start:tag_end]
    assert "btn-primary" in tag, "browse-folder-btn must have btn-primary class"


def test_drop_zone_copy_foregrounds_whole_study():
    """Drop zone title and hint mention study folder / ZIP."""
    html = _index_html()
    assert "Drop a DICOM study folder or ZIP here" in html
    assert "whole studies" in html.lower() or "whole study" in html.lower() or "Supports whole studies" in html


# ── Unit 7: Reset banners ────────────────────────────────────────────────────


def test_show_banner_accepts_level_parameter():
    """showBanner signature accepts a level argument."""
    html = _index_html()
    assert "function showBanner(msg, level" in html


def test_banner_css_has_success_and_warn_variants():
    """CSS defines .banner.success and .banner.warn classes."""
    html = _index_html()
    assert ".banner.success" in html
    assert ".banner.warn" in html


def test_reset_handler_checks_platform_reset_field():
    """Reset click handler inspects platform_reset in response."""
    html = _index_html()
    assert "data.platform_reset" in html
    assert "Demo reset — platform is clean" in html
    assert "demo_mode_disabled" in html


# ── Unit 9: UI polish — report download, reset label, done checkmark ─────────


def test_download_report_button_present():
    """renderReportSection includes a 'Download report' anchor with a data URI."""
    html = _index_html()
    assert 'download="ai-report.txt"' in html


def test_download_report_uses_data_uri():
    """The Download report href uses a data:text/plain URI scheme."""
    html = _index_html()
    assert "data:text/plain;charset=utf-8," in html


def test_download_report_label():
    """The Download report anchor has the correct visible label."""
    html = _index_html()
    assert "Download report" in html


def test_download_report_uses_encode_uri_component():
    """The data URI encodes the report text via encodeURIComponent."""
    html = _index_html()
    assert "encodeURIComponent(s.report_text)" in html


def test_download_report_guarded_by_report_text():
    """Download report is only rendered when report_text is present (early-return guard)."""
    html = _index_html()
    assert "if (!s.report_text)" in html


def test_reset_button_label_is_reset_not_reset_demo():
    """The Reset toolbar button label is 'Reset', not 'Reset demo'."""
    html = _index_html()
    assert "Reset demo" not in html
    # The button id must still be intact
    assert 'id="btn-reset-demo"' in html


def test_cp_done_has_solid_green_background():
    """The .cp-done CSS uses a solid green fill (not a translucent rgba)."""
    html = _index_html()
    assert "background: #10b981" in html


def test_cp_done_has_white_icon_color():
    """The .cp-done CSS sets color to white so the SVG checkmark is white on green."""
    html = _index_html()
    # The relevant block must set color to #fff
    start = html.index(".checkpoint.cp-done")
    end = html.index("}", start)
    block = html[start:end]
    assert "color: #fff" in block


def test_cp_done_uses_solid_border():
    """The .cp-done border uses a solid green color, not rgba."""
    html = _index_html()
    start = html.index(".checkpoint.cp-done")
    end = html.index("}", start)
    block = html[start:end]
    assert "rgba" not in block


def test_other_checkpoint_states_unchanged():
    """The cp-pending and cp-none states are unaffected by the cp-done change."""
    html = _index_html()
    assert "color: #a5b4fc" in html   # cp-pending color unchanged
    assert "background: rgba(99,102,241" in html  # cp-pending background unchanged


# ── Unit 8: AI SR download button ────────────────────────────────────────────


def test_sr_download_url_template_present():
    """renderReportSection builds the SR download URL from report_sop_instance_uid."""
    html = _index_html()
    assert "/api/scp-results/${escHtml(s.report_sop_instance_uid)}" in html


def test_sr_download_guarded_by_report_sop_instance_uid():
    """The Download SR link is only rendered when report_sop_instance_uid is truthy."""
    html = _index_html()
    assert "s.report_sop_instance_uid" in html


def test_sr_download_has_download_attribute():
    """The SR download anchor uses the HTML download attribute."""
    html = _index_html()
    # The anchor must carry the `download` attribute so the browser saves the file
    assert 'href="/api/scp-results/${escHtml(s.report_sop_instance_uid)}" download' in html


def test_sr_download_label_present():
    """The Download SR link label is visible in the markup."""
    html = _index_html()
    assert "Download SR" in html


# ── Unit 8: Full DICOM tag viewer ────────────────────────────────────────────


def test_all_tags_state_variables_declared():
    """_allTagsExpanded and _allTagsCache are declared as module-level state."""
    html = _index_html()
    assert "_allTagsExpanded" in html
    assert "_allTagsCache" in html


def test_all_tags_state_cleared_in_reset_handler():
    """Reset handler clears both all-tags state variables."""
    html = _index_html()
    assert "_allTagsExpanded.clear()" in html
    assert "_allTagsCache.clear()" in html


def test_all_tags_slot_id_pattern_present():
    """The detail panel includes an all-tags slot div using the expected id prefix."""
    html = _index_html()
    assert "all-tags-slot-" in html


def test_toggle_all_tags_function_present():
    """toggleAllTags() function is defined."""
    html = _index_html()
    assert "function toggleAllTags(" in html


def test_all_tags_endpoint_reference_present():
    """fetchAndRenderAllTags fetches /api/worklist/<uid>/all-tags."""
    html = _index_html()
    assert "/all-tags`" in html or "/all-tags'" in html or "/all-tags\"" in html or "}/all-tags`" in html


def test_all_tags_spinner_present_in_fetch_path():
    """fetchAndRenderAllTags shows a spinner while loading."""
    html = _index_html()
    assert "spinner-sm" in html


def test_render_all_tags_table_function_present():
    """renderAllTagsTable() function is defined."""
    html = _index_html()
    assert "function renderAllTagsTable(" in html


def test_all_tags_table_columns_present():
    """The tags table has Tag, Keyword, VR, and Value column headers."""
    html = _index_html()
    assert "<th>Tag</th>" in html
    assert "<th>Keyword</th>" in html
    assert "<th>VR</th>" in html
    assert "<th>Value</th>" in html


def test_toggle_button_wired_to_toggle_all_tags():
    """The toggle button in the detail panel calls toggleAllTags()."""
    html = _index_html()
    assert "onclick=\"toggleAllTags(" in html


# ── Unit 10: getElementById cssEscape bug fix ────────────────────────────────


def test_fetch_anon_headers_uses_literal_uid_not_css_escaped():
    """fetchAndRenderAnonHeaders must use literal uid in getElementById, not cssEscape."""
    html = _index_html()
    start = html.index("async function fetchAndRenderAnonHeaders(")
    end = html.index("\n  async function ", start + 1)
    body = html[start:end]
    assert "`phi-slot-${uid}`" in body, "phi-slot getElementById must use literal uid"
    assert "`phi-slot-${cssEscape(uid)}`" not in body, "cssEscape must NOT be used in getElementById"


def test_fetch_all_tags_uses_literal_uid_not_css_escaped():
    """fetchAndRenderAllTags must use literal uid in getElementById, not cssEscape."""
    html = _index_html()
    start = html.index("async function fetchAndRenderAllTags(")
    end = html.index("\n  function renderAllTagsTable(", start + 1)
    body = html[start:end]
    assert "`all-tags-slot-${uid}`" in body, "all-tags-slot getElementById must use literal uid"
    assert "`all-tags-slot-${cssEscape(uid)}`" not in body, "cssEscape must NOT be used in getElementById"


def test_css_escape_helper_still_present():
    """cssEscape helper function must still exist (used by flashRow querySelector)."""
    html = _index_html()
    assert "function cssEscape(" in html


def test_flash_row_still_uses_css_escape():
    """flashRow still uses cssEscape for querySelector (CSS selector context — correct)."""
    html = _index_html()
    start = html.index("function flashRow(")
    end = html.index("}", start)
    body = html[start:end]
    assert "cssEscape" in body


def test_fetch_all_tags_has_error_path_in_catch():
    """fetchAndRenderAllTags catch block sets slot.innerHTML to an error string."""
    html = _index_html()
    start = html.index("async function fetchAndRenderAllTags(")
    end = html.index("\n  function renderAllTagsTable(", start + 1)
    body = html[start:end]
    assert "catch" in body
    catch_start = body.index("catch")
    catch_body = body[catch_start:]
    assert "slot.innerHTML" in catch_body, "catch block must render an error into the slot"


# ── Server still serves the page ─────────────────────────────────────────────


def test_index_route_returns_html(client):
    resp = client.get("/")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "<title>PACS Simulator" in body
    assert 'id="worklist-tbody"' in body
