"""Tests for app.scp — inbound C-STORE SCP result receiver."""

import sys
import os
from datetime import timezone
from unittest.mock import MagicMock, patch, call

import pytest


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
    with patch("app.scp._ae"), patch("app.scp._server"):
        from app.scp import _sop_class_description
        assert _sop_class_description("1.2.840.10008.5.1.4.1.1.88.11") == "Basic Text SR"


def test_sop_class_description_unknown_uid():
    """Unknown UID returns a string starting with 'DICOM ('."""
    with patch("app.scp._ae"), patch("app.scp._server"):
        from app.scp import _sop_class_description
        result = _sop_class_description("9.9.9.9.9.9.9.9.9.9.9.9")
        assert result.startswith("DICOM (")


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
    """handle_store inserts a result entry with correct filename and sop_class_desc."""
    import app.scp as scp_mod

    event = _make_store_event("9.8.7.6", "1.2.840.10008.5.1.4.1.1.88.11")

    original_results = list(scp_mod._results)
    try:
        with patch("app.events.broadcast"):
            scp_mod.handle_store(event)

        # Find the entry we just added
        found = next(
            (r for r in scp_mod._results if r["sop_instance_uid"] == "9.8.7.6"),
            None,
        )
        assert found is not None
        assert found["filename"] == "9.8.7.6.dcm"
        assert found["sop_class_desc"] == "Basic Text SR"
        assert "timestamp" in found
    finally:
        # Restore original state to avoid test pollution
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


# ---------------------------------------------------------------------------
# get_results
# ---------------------------------------------------------------------------

def test_get_results_returns_copy_newest_first():
    """get_results returns entries newest-first (most recently inserted is index 0)."""
    import app.scp as scp_mod

    original_results = list(scp_mod._results)
    try:
        # Insert two entries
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
