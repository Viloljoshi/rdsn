"""Tests for ai_vendor_simulator.app — Flask route tests.

AI_VENDOR_SCP_AUTOSTART is set to "0" before importing the app so that no
real DICOM port is bound during test collection.
"""

import importlib
import os

import pytest

# Guard: ensure the SCP does not start when the module is imported during tests.
os.environ["AI_VENDOR_SCP_AUTOSTART"] = "0"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def flask_app():
    """Create the Flask app with SCP autostart disabled."""
    # Re-import with autostart disabled so _server remains None.
    import ai_vendor_simulator.main as main_mod
    import ai_vendor_simulator.app as app_mod

    importlib.reload(main_mod)
    importlib.reload(app_mod)

    yield app_mod.app


@pytest.fixture
def client(flask_app):
    """Return a Flask test client."""
    flask_app.config["TESTING"] = True
    with flask_app.test_client() as c:
        yield c


@pytest.fixture(autouse=True)
def reset_completed(flask_app):
    """Clear _completed before and after each test."""
    import ai_vendor_simulator.main as m

    m._completed.clear()
    yield
    m._completed.clear()


# ---------------------------------------------------------------------------
# Route tests
# ---------------------------------------------------------------------------


def test_status_returns_empty_list(client):
    """GET /api/status with empty _completed returns 200 and empty studies list."""
    resp = client.get("/api/status")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data == {"studies": []}


def test_status_returns_completed_entries(client):
    """GET /api/status returns the one entry present in _completed."""
    import ai_vendor_simulator.main as m

    entry = {
        "study_uid": "1.2.3.4",
        "file_count": 2,
        "status": "sr_sent",
        "timestamp": "2026-04-15T00:00:00",
        "modality": "CT",
    }
    m._completed.append(entry)

    resp = client.get("/api/status")
    assert resp.status_code == 200
    data = resp.get_json()
    assert len(data["studies"]) == 1
    assert data["studies"][0] == entry


@pytest.mark.skip(reason="skipped until Unit 4 creates static/index.html")
def test_root_returns_html(client):
    """GET / returns 200 with text/html content-type."""
    resp = client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.content_type


def test_status_caps_at_50(client):
    """GET /api/status returns at most 50 entries even when _completed has 60."""
    import ai_vendor_simulator.main as m

    for i in range(60):
        m._completed.append({
            "study_uid": f"1.2.3.{i}",
            "file_count": 1,
            "status": "sr_sent",
            "timestamp": "2026-04-15T00:00:00",
            "modality": "CT",
        })

    resp = client.get("/api/status")
    assert resp.status_code == 200
    data = resp.get_json()
    assert len(data["studies"]) <= 50


def test_autostart_guard_no_port_binding():
    """With AI_VENDOR_SCP_AUTOSTART=0, main._server remains None."""
    import importlib

    os.environ["AI_VENDOR_SCP_AUTOSTART"] = "0"
    import ai_vendor_simulator.main as m

    importlib.reload(m)
    assert m._server is None
