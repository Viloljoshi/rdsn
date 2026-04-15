"""Tests for app.scp — inbound C-STORE SCP result receiver."""

import io
import os
from datetime import datetime
from unittest.mock import MagicMock, patch

import pydicom
import pydicom.uid
from pydicom.dataset import Dataset, FileMetaDataset

# Prevent the module-level _ae.start_server() from binding a real port during tests.
os.environ.setdefault("PACS_SCP_AUTOSTART", "0")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_store_event(
    sop_instance_uid: str = "1.2.3",
    sop_class_uid: str = "1.2.840.10008.5.1.4.1.1.88.11",
    *,
    study_instance_uid: str | None = None,
    content_sequence: list | None = None,
    source_ae: str = "AI_VENDOR",
):
    """Build a minimal mock EVT_C_STORE event.

    ``content_sequence`` accepts a list of objects exposing ``ValueType`` and
    ``TextValue`` attributes (use MagicMock or a small dataclass). Defaults to
    no ContentSequence.
    """
    ds = MagicMock(spec=["SOPInstanceUID", "SOPClassUID", "StudyInstanceUID", "ContentSequence"])
    ds.SOPInstanceUID = sop_instance_uid
    ds.SOPClassUID = sop_class_uid
    ds.StudyInstanceUID = study_instance_uid if study_instance_uid is not None else ""
    if content_sequence is None:
        # MagicMock(spec=[...]) raises AttributeError on undeclared attrs;
        # for the "no SR text" path we want getattr(ds, "ContentSequence")
        # to return None, mimicking pydicom's behavior for absent tags.
        ds.ContentSequence = None
    else:
        ds.ContentSequence = content_sequence

    event = MagicMock()
    event.dataset = ds
    event.assoc.requestor.ae_title = source_ae
    return event


def _content_item(value_type: str, text_value: str | None = None):
    item = MagicMock(spec=["ValueType", "TextValue"])
    item.ValueType = value_type
    if text_value is None:
        item.TextValue = None
    else:
        item.TextValue = text_value
    return item


def _make_real_dataset(sop_instance_uid: str = "1.2.3.real") -> Dataset:
    """Return a minimal but serialisable pydicom Dataset (not a MagicMock)."""
    ds = Dataset()
    ds.file_meta = FileMetaDataset()
    ds.file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.88.11"
    ds.file_meta.MediaStorageSOPInstanceUID = sop_instance_uid
    ds.file_meta.TransferSyntaxUID = "1.2.840.10008.1.2.1"
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.88.11"
    ds.SOPInstanceUID = sop_instance_uid
    ds.StudyInstanceUID = "1.2.3.study"
    ds.ContentSequence = None
    return ds


def _make_real_store_event(sop_instance_uid: str = "1.2.3.real", source_ae: str = "AI") -> MagicMock:
    """Build an EVT_C_STORE event with a real pydicom Dataset (not a MagicMock)."""
    event = MagicMock()
    event.dataset = _make_real_dataset(sop_instance_uid)
    event.assoc.requestor.ae_title = source_ae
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


# ---------------------------------------------------------------------------
# SR text extraction (_extract_sr_text)
# ---------------------------------------------------------------------------

def test_extract_sr_text_basic_text_sr():
    """Single TEXT item in ContentSequence returns its TextValue."""
    from app.scp import _extract_sr_text

    ds = MagicMock(spec=["ContentSequence"])
    ds.ContentSequence = [_content_item("TEXT", "No significant findings.")]
    assert _extract_sr_text(ds) == "No significant findings."


def test_extract_sr_text_multiple_text_items_joined_with_newlines():
    from app.scp import _extract_sr_text

    ds = MagicMock(spec=["ContentSequence"])
    ds.ContentSequence = [
        _content_item("TEXT", "First line."),
        _content_item("TEXT", "Second line."),
    ]
    assert _extract_sr_text(ds) == "First line.\nSecond line."


def test_extract_sr_text_skips_non_text_items():
    """ContentSequence items with non-TEXT ValueType are ignored."""
    from app.scp import _extract_sr_text

    ds = MagicMock(spec=["ContentSequence"])
    ds.ContentSequence = [
        _content_item("CONTAINER"),
        _content_item("TEXT", "Only this."),
        _content_item("CODE"),
    ]
    assert _extract_sr_text(ds) == "Only this."


def test_extract_sr_text_no_content_sequence_returns_none():
    from app.scp import _extract_sr_text

    ds = MagicMock(spec=["ContentSequence"])
    ds.ContentSequence = None
    assert _extract_sr_text(ds) is None


def test_extract_sr_text_text_value_missing_returns_none():
    """ContentSequence with TEXT items but no TextValue returns None."""
    from app.scp import _extract_sr_text

    ds = MagicMock(spec=["ContentSequence"])
    ds.ContentSequence = [_content_item("TEXT", None)]
    assert _extract_sr_text(ds) is None


# ---------------------------------------------------------------------------
# handle_store: SR + worklist linking
# ---------------------------------------------------------------------------

def test_handle_store_links_sr_to_worklist_by_study_uid():
    """When an SR carries StudyInstanceUID, worklist.apply_result is called."""
    import app.scp as scp_mod

    event = _make_store_event(
        "sr.1.2.3",
        "1.2.840.10008.5.1.4.1.1.88.11",
        study_instance_uid="study.42",
        content_sequence=[_content_item("TEXT", "Report body.")],
        source_ae="AI_VENDOR",
    )

    fake_apply = MagicMock()
    original_results = list(scp_mod._results)
    try:
        with patch("app.events.broadcast"), \
             patch("app.worklist.apply_result", fake_apply):
            result = scp_mod.handle_store(event)

        assert result == 0x0000
        fake_apply.assert_called_once()
        kwargs = fake_apply.call_args.kwargs
        assert fake_apply.call_args.args[0] == "study.42"
        assert kwargs["report_text"] == "Report body."
        assert kwargs["sop_class_desc"] == "Basic Text SR"
        assert kwargs["source_ae"] == "AI_VENDOR"
    finally:
        with scp_mod._lock:
            scp_mod._results[:] = original_results


def test_handle_store_no_study_uid_skips_worklist_call():
    """When the dataset has no StudyInstanceUID, apply_result is not called."""
    import app.scp as scp_mod

    event = _make_store_event(
        "sr.no-study",
        "1.2.840.10008.5.1.4.1.1.88.11",
        study_instance_uid="",  # empty → falsy
        content_sequence=None,
    )

    fake_apply = MagicMock()
    original_results = list(scp_mod._results)
    try:
        with patch("app.events.broadcast"), \
             patch("app.worklist.apply_result", fake_apply):
            scp_mod.handle_store(event)

        fake_apply.assert_not_called()
    finally:
        with scp_mod._lock:
            scp_mod._results[:] = original_results


def test_handle_store_worklist_failure_does_not_break_cstore():
    """A worklist.apply_result exception is swallowed; SCP returns 0x0000."""
    import app.scp as scp_mod

    event = _make_store_event(
        "sr.fail",
        study_instance_uid="study.boom",
        content_sequence=[_content_item("TEXT", "x")],
    )

    original_results = list(scp_mod._results)
    try:
        with patch("app.events.broadcast"), \
             patch("app.worklist.apply_result", side_effect=RuntimeError("boom")):
            result = scp_mod.handle_store(event)
        assert result == 0x0000
    finally:
        with scp_mod._lock:
            scp_mod._results[:] = original_results


def test_handle_store_entry_includes_report_fields():
    """The persisted entry includes report_text, study_instance_uid, source_ae."""
    import app.scp as scp_mod

    event = _make_store_event(
        "sr.persist",
        study_instance_uid="study.persist",
        content_sequence=[_content_item("TEXT", "Persisted report.")],
        source_ae="AI_VENDOR",
    )
    original_results = list(scp_mod._results)
    try:
        with patch("app.events.broadcast"), patch("app.worklist.apply_result"):
            scp_mod.handle_store(event)

        latest = scp_mod._results[0]
        assert latest["study_instance_uid"] == "study.persist"
        assert latest["report_text"] == "Persisted report."
        assert latest["source_ae"] == "AI_VENDOR"
    finally:
        with scp_mod._lock:
            scp_mod._results[:] = original_results


# ---------------------------------------------------------------------------
# dicom_bytes storage and get_result_bytes
# ---------------------------------------------------------------------------

def test_handle_store_stores_dicom_bytes_for_real_dataset():
    """With a real pydicom Dataset, entry dicom_bytes is non-None bytes."""
    import app.scp as scp_mod

    event = _make_real_store_event("1.2.real.bytes")
    original_results = list(scp_mod._results)
    try:
        with patch("app.events.broadcast"), patch("app.worklist.apply_result"):
            scp_mod.handle_store(event)

        entry = next(r for r in scp_mod._results if r["sop_instance_uid"] == "1.2.real.bytes")
        assert entry["dicom_bytes"] is not None
        assert isinstance(entry["dicom_bytes"], bytes)
        assert len(entry["dicom_bytes"]) > 0
    finally:
        with scp_mod._lock:
            scp_mod._results[:] = original_results


def test_handle_store_dicom_bytes_none_for_mock_dataset():
    """MagicMock Dataset cannot be serialised — dicom_bytes is None, but
    handle_store still returns 0x0000 (graceful fallback)."""
    import app.scp as scp_mod

    event = _make_store_event("1.2.mock.bytes")
    original_results = list(scp_mod._results)
    try:
        with patch("app.events.broadcast"), patch("app.worklist.apply_result"):
            result = scp_mod.handle_store(event)

        assert result == 0x0000
        entry = next(r for r in scp_mod._results if r["sop_instance_uid"] == "1.2.mock.bytes")
        assert entry["dicom_bytes"] is None
    finally:
        with scp_mod._lock:
            scp_mod._results[:] = original_results


def test_handle_store_broadcast_excludes_dicom_bytes():
    """SSE broadcast payload must NOT contain dicom_bytes."""
    import app.scp as scp_mod

    event = _make_real_store_event("1.2.bcast.bytes")
    broadcast_calls = []
    original_results = list(scp_mod._results)
    try:
        with patch("app.events.broadcast", side_effect=broadcast_calls.append), \
             patch("app.worklist.apply_result"):
            scp_mod.handle_store(event)

        assert len(broadcast_calls) == 1
        payload = broadcast_calls[0]
        assert "dicom_bytes" not in payload
        assert payload["sop_instance_uid"] == "1.2.bcast.bytes"
    finally:
        with scp_mod._lock:
            scp_mod._results[:] = original_results


def test_get_result_bytes_returns_bytes_for_known_uid():
    """get_result_bytes returns the stored bytes for a known SOP Instance UID."""
    import app.scp as scp_mod

    event = _make_real_store_event("1.2.lookup.bytes")
    original_results = list(scp_mod._results)
    try:
        with patch("app.events.broadcast"), patch("app.worklist.apply_result"):
            scp_mod.handle_store(event)

        result = scp_mod.get_result_bytes("1.2.lookup.bytes")
        assert result is not None
        assert isinstance(result, bytes)
    finally:
        with scp_mod._lock:
            scp_mod._results[:] = original_results


def test_get_result_bytes_returns_none_for_unknown_uid():
    """get_result_bytes returns None when the UID is not in _results."""
    import app.scp as scp_mod

    assert scp_mod.get_result_bytes("does.not.exist") is None


def test_get_result_bytes_returns_none_after_reset():
    """get_result_bytes returns None once scp.reset() has been called."""
    import app.scp as scp_mod

    event = _make_real_store_event("1.2.reset.bytes")
    original_results = list(scp_mod._results)
    try:
        with patch("app.events.broadcast"), patch("app.worklist.apply_result"):
            scp_mod.handle_store(event)

        assert scp_mod.get_result_bytes("1.2.reset.bytes") is not None
        scp_mod.reset()
        assert scp_mod.get_result_bytes("1.2.reset.bytes") is None
    finally:
        with scp_mod._lock:
            scp_mod._results[:] = original_results


# ---------------------------------------------------------------------------
# handle_store: sop_instance_uid passed to apply_result
# ---------------------------------------------------------------------------

def test_handle_store_passes_sop_instance_uid_to_apply_result():
    """apply_result receives sop_instance_uid matching the SR's SOP Instance UID."""
    import app.scp as scp_mod

    event = _make_real_store_event("1.2.sop.pass")
    event.dataset.StudyInstanceUID = "1.2.study.pass"

    fake_apply = MagicMock()
    original_results = list(scp_mod._results)
    try:
        with patch("app.events.broadcast"), \
             patch("app.worklist.apply_result", fake_apply):
            scp_mod.handle_store(event)

        fake_apply.assert_called_once()
        assert fake_apply.call_args.kwargs.get("sop_instance_uid") == "1.2.sop.pass"
    finally:
        with scp_mod._lock:
            scp_mod._results[:] = original_results
