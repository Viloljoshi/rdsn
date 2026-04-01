"""Tests for app.queue — send queue state management.

C-STORE network calls are mocked; we verify state transitions only.
"""

import time
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture(autouse=True)
def reset_queue():
    """Clear queue state between tests."""
    import app.queue as q
    q._pending.clear()
    q._all_items.clear()
    yield
    q._pending.clear()
    q._all_items.clear()


def test_add_file_sets_queued_status():
    """add_file() returns an ID and the item starts with status 'queued'."""
    import app.queue as q
    item_id = q.add_file("test.dcm", b"\x00" * 16)
    assert item_id
    items = q.get_status()
    assert len(items) == 1
    assert items[0]["status"] == "queued"
    assert items[0]["filename"] == "test.dcm"
    assert items[0]["id"] == item_id


def test_get_status_returns_newest_first():
    """get_status() returns items newest first (most recently added at index 0)."""
    import app.queue as q
    q.add_file("first.dcm", b"1")
    q.add_file("second.dcm", b"2")
    items = q.get_status()
    assert items[0]["filename"] == "second.dcm"
    assert items[1]["filename"] == "first.dcm"


def test_get_status_excludes_raw_data():
    """get_status() must not include the raw DICOM bytes in the response."""
    import app.queue as q
    q.add_file("scan.dcm", b"\xde\xad\xbe\xef")
    items = q.get_status()
    assert "data" not in items[0]


def test_send_dicom_sets_done_on_success(monkeypatch):
    """_send_dicom() sets status 'done' when C-STORE returns Status 0x0000."""
    import app.queue as q

    # Build a fake dataset that parses cleanly.
    fake_dataset = MagicMock()
    fake_dataset.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"

    fake_status = MagicMock()
    fake_status.Status = 0x0000

    fake_assoc = MagicMock()
    fake_assoc.is_established = True
    fake_assoc.send_c_store.return_value = fake_status

    fake_ae = MagicMock()
    fake_ae.associate.return_value = fake_assoc

    item = {"id": "x", "filename": "a.dcm", "data": b"raw", "status": "sending", "error": None}

    with patch("app.queue.pydicom.dcmread", return_value=fake_dataset), \
         patch("app.queue.AE", return_value=fake_ae):
        q._send_dicom(item)

    assert item["status"] == "done"
    assert item["error"] is None
    fake_assoc.release.assert_called_once()


def test_send_dicom_sets_failed_on_nonzero_cstore_status(monkeypatch):
    """_send_dicom() sets status 'failed' when C-STORE returns a non-zero status."""
    import app.queue as q

    fake_dataset = MagicMock()
    fake_dataset.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"

    fake_status = MagicMock()
    fake_status.Status = 0xA700  # Out of resources

    fake_assoc = MagicMock()
    fake_assoc.is_established = True
    fake_assoc.send_c_store.return_value = fake_status

    fake_ae = MagicMock()
    fake_ae.associate.return_value = fake_assoc

    item = {"id": "x", "filename": "a.dcm", "data": b"raw", "status": "sending", "error": None}

    with patch("app.queue.pydicom.dcmread", return_value=fake_dataset), \
         patch("app.queue.AE", return_value=fake_ae):
        q._send_dicom(item)

    assert item["status"] == "failed"
    assert "0xA700" in item["error"]


def test_send_dicom_sets_failed_when_association_not_established():
    """_send_dicom() sets status 'failed' when the C-STORE association cannot be made."""
    import app.queue as q

    fake_dataset = MagicMock()
    fake_dataset.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"

    fake_assoc = MagicMock()
    fake_assoc.is_established = False

    fake_ae = MagicMock()
    fake_ae.associate.return_value = fake_assoc

    item = {"id": "x", "filename": "a.dcm", "data": b"raw", "status": "sending", "error": None}

    with patch("app.queue.pydicom.dcmread", return_value=fake_dataset), \
         patch("app.queue.AE", return_value=fake_ae):
        q._send_dicom(item)

    assert item["status"] == "failed"
    assert item["error"]


def test_send_dicom_sets_failed_on_bad_dicom():
    """_send_dicom() sets status 'failed' when the file is not valid DICOM."""
    import app.queue as q
    import pydicom

    item = {"id": "x", "filename": "bad.dcm", "data": b"not dicom", "status": "sending", "error": None}

    with patch("app.queue.pydicom.dcmread", side_effect=Exception("Invalid DICOM")):
        q._send_dicom(item)

    assert item["status"] == "failed"
    assert "Invalid DICOM" in item["error"]


def test_trim_history_keeps_last_50_completed():
    """_trim_history() drops oldest completed items beyond MAX_HISTORY=50."""
    import app.queue as q

    # Add 60 completed items
    for i in range(60):
        item = {"id": str(i), "filename": f"f{i}.dcm", "data": b"", "status": "done", "error": None}
        q._all_items.append(item)

    with q._lock:
        q._trim_history()

    completed = [i for i in q._all_items if i["status"] == "done"]
    assert len(completed) == q.MAX_HISTORY
    # Oldest items (0-9) should be dropped; newest retained
    remaining_ids = {item["id"] for item in q._all_items}
    assert "0" not in remaining_ids
    assert "59" in remaining_ids
