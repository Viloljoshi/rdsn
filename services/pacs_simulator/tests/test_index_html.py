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


# ── Server still serves the page ─────────────────────────────────────────────


def test_index_route_returns_html(client):
    resp = client.get("/")
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "<title>PACS Simulator" in body
    assert 'id="worklist-tbody"' in body
