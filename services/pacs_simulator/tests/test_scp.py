"""Tests for app.scp — inbound C-STORE SCP result receiver."""

import os
from datetime import datetime
from unittest.mock import MagicMock, patch

# Prevent the module-level _ae.start_server() from binding a real port during tests.
os.environ.setdefault("PACS_SCP_AUTOSTART", "0")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_store_event(sop_instance_uid: str = "1.2.3", sop_class_uid: str = "1.2.840.10008.5.1.4.1.1.88.11"):
    """Build a minimal mock EVT_C_STORE event."""
    ds = MagicMock()
    ds.SOPInstanceUID = sop_instance_uid
    ds.SOPClassUID = sop_class_uid

    event = MagicMock()
    event.dataset = ds
    return event


# ---------------------------------------------------------------------------
# SOP class description
# ---------------------------------------------------------------------------

def test_sop_class_description_basic_text_sr():
    """Known SR SOP class UID returns 'Basic Text SR'."""
    from app.scp import _sop_class_description
    assert _sop_class_description("1.2.840.10008.5.1.4.1.1.88.11") == "Basic Text SR"


def test_sop_class_description_unknown_uid():
    """Unknown UID returns 'DICOM (<prefix>...)' where prefix is the first 20 chars."""
    from app.scp import _sop_class_description

    uid = "9.9.9.9.9.9.9.9.9.9.9.9"
    result = _sop_class_description(uid)
    expected_prefix = uid[:20]
    assert result == f"DICOM ({expected_prefix}...)"


def test_sop_class_description_short_uid_no_ellipsis():
    """UIDs shorter than 20 characters get no trailing ellipsis."""
    from app.scp import _sop_class_description

    uid = "1.2.3.4"
    result = _sop_class_description(uid)
    assert result == f"DICOM ({uid})"
    assert "..." not in result


# ---------------------------------------------------------------------------
# handle_store
# ---------------------------------------------------------------------------

def test_handle_store_returns_success_status():
    """handle_store returns 0x0000 (C-STORE success) for any valid dataset."""
    import app.scp as scp_mod

    event = _make_store_event("1.2.3.4")
    original_results = list(scp_mod._results)
    try:
        with patch("app.events.broadcast"):
            result = scp_mod.handle_store(event)
        assert result == 0x0000
    finally:
        with scp_mod._lock:
            scp_mod._results[:] = original_results


def test_handle_store_appends_entry():
    """handle_store inserts a result entry with correct fields including UTC timestamp."""
    import app.scp as scp_mod

    event = _make_store_event("9.8.7.6", "1.2.840.10008.5.1.4.1.1.88.11")

    original_results = list(scp_mod._results)
    try:
        with patch("app.events.broadcast"):
            scp_mod.handle_store(event)

        found = next(
            (r for r in scp_mod._results if r["sop_instance_uid"] == "9.8.7.6"),
            None,
        )
        assert found is not None
        assert found["filename"] == "9.8.7.6.dcm"
        assert found["sop_class_desc"] == "Basic Text SR"

        # Timestamp must be a valid, timezone-aware ISO-8601 UTC string.
        dt = datetime.fromisoformat(found["timestamp"])
        assert dt.tzinfo is not None, "timestamp must be timezone-aware"
    finally:
        with scp_mod._lock:
            scp_mod._results[:] = original_results


def test_handle_store_broadcasts_result_received_event():
    """handle_store broadcasts a result_received SSE event."""
    import app.scp as scp_mod

    event = _make_store_event("5.5.5.5")
    broadcast_calls = []

    original_results = list(scp_mod._results)
    try:
        with patch("app.events.broadcast", side_effect=broadcast_calls.append):
            scp_mod.handle_store(event)

        assert len(broadcast_calls) == 1
        payload = broadcast_calls[0]
        assert payload["type"] == "result_received"
        assert payload["sop_instance_uid"] == "5.5.5.5"
    finally:
        with scp_mod._lock:
            scp_mod._results[:] = original_results


def test_handle_store_broadcast_failure_does_not_raise():
    """handle_store continues silently if broadcast raises."""
    import app.scp as scp_mod

    event = _make_store_event("6.6.6.6")
    original_results = list(scp_mod._results)
    try:
        with patch("app.events.broadcast", side_effect=RuntimeError("SSE gone")):
            result = scp_mod.handle_store(event)  # must not raise

        assert result == 0x0000
    finally:
        with scp_mod._lock:
            scp_mod._results[:] = original_results


def test_handle_store_caps_results_at_max():
    """handle_store evicts oldest entries to keep _results at or below MAX_RESULTS."""
    import app.scp as scp_mod

    original_results = list(scp_mod._results)
    try:
        # Fill to just over MAX_RESULTS
        overfill = [
            {"sop_instance_uid": f"uid-{i}", "filename": f"uid-{i}.dcm",
             "timestamp": "t", "sop_class_desc": "CT Image"}
            for i in range(scp_mod.MAX_RESULTS + 5)
        ]
        with scp_mod._lock:
            scp_mod._results[:] = overfill

        with patch("app.events.broadcast"):
            scp_mod.handle_store(_make_store_event("NEW"))

        assert len(scp_mod._results) <= scp_mod.MAX_RESULTS
    finally:
        with scp_mod._lock:
            scp_mod._results[:] = original_results


# ---------------------------------------------------------------------------
# get_results
# ---------------------------------------------------------------------------

def test_get_results_returns_copy_newest_first():
    """get_results returns entries in insertion order and is a copy."""
    import app.scp as scp_mod

    original_results = list(scp_mod._results)
    try:
        with scp_mod._lock:
            scp_mod._results[:] = [
                {"sop_instance_uid": "FIRST", "filename": "FIRST.dcm",
                 "timestamp": "t1", "sop_class_desc": "CT Image"},
                {"sop_instance_uid": "SECOND", "filename": "SECOND.dcm",
                 "timestamp": "t2", "sop_class_desc": "MR Image"},
            ]

        results = scp_mod.get_results()
        assert results[0]["sop_instance_uid"] == "FIRST"
        assert results[1]["sop_instance_uid"] == "SECOND"

        # Verify it's a copy (mutations don't affect internal state)
        results.clear()
        assert len(scp_mod.get_results()) == 2
    finally:
        with scp_mod._lock:
            scp_mod._results[:] = original_results
