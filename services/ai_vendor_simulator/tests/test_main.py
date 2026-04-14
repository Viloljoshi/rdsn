"""Tests for ai_vendor_simulator.main — SR generation, SCU send, and handlers."""

from unittest.mock import MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# SR building
# ---------------------------------------------------------------------------


def test_build_sr_has_correct_sop_class():
    """_build_sr returns a dataset with Basic Text SR SOP class."""
    from ai_vendor_simulator.main import _build_sr

    sr = _build_sr("1.2.3.4.5")
    assert str(sr.SOPClassUID) == "1.2.840.10008.5.1.4.1.1.88.11"
    assert str(sr.file_meta.MediaStorageSOPClassUID) == "1.2.840.10008.5.1.4.1.1.88.11"


def test_build_sr_carries_study_uid():
    """_build_sr sets StudyInstanceUID to the provided value."""
    from ai_vendor_simulator.main import _build_sr

    sr = _build_sr("9.8.7.6.5")
    assert str(sr.StudyInstanceUID) == "9.8.7.6.5"


def test_build_sr_has_content_sequence():
    """_build_sr includes a ContentSequence item with the mock report text."""
    from ai_vendor_simulator.main import _build_sr, MOCK_REPORT_TEXT

    sr = _build_sr("1.2.3")
    assert hasattr(sr, "ContentSequence")
    assert len(sr.ContentSequence) == 1
    item = sr.ContentSequence[0]
    assert item.ValueType == "TEXT"
    assert "demo AI vendor" in item.TextValue
    assert item.TextValue == MOCK_REPORT_TEXT


def test_build_sr_has_unique_sop_instance_uid():
    """Each call to _build_sr generates a fresh SOPInstanceUID."""
    from ai_vendor_simulator.main import _build_sr

    sr1 = _build_sr("1.2.3")
    sr2 = _build_sr("1.2.3")
    assert str(sr1.SOPInstanceUID) != str(sr2.SOPInstanceUID)


def test_build_sr_modality_is_sr():
    """_build_sr sets Modality to 'SR'."""
    from ai_vendor_simulator.main import _build_sr

    sr = _build_sr("1.2.3")
    assert sr.Modality == "SR"


# ---------------------------------------------------------------------------
# SR sending
# ---------------------------------------------------------------------------


def test_send_sr_associates_to_platform():
    """_send_sr calls ae.associate with the configured host/port/ae_title."""
    from ai_vendor_simulator.main import _build_sr, _send_sr
    import ai_vendor_simulator.main as m

    sr = _build_sr("1.2.3.4")

    mock_assoc = MagicMock()
    mock_assoc.is_established = True
    mock_status = MagicMock()
    mock_status.Status = 0x0000
    mock_assoc.send_c_store.return_value = mock_status

    mock_ae = MagicMock()
    mock_ae.associate.return_value = mock_assoc

    with patch("ai_vendor_simulator.main.AE", return_value=mock_ae):
        _send_sr(sr)

    mock_ae.associate.assert_called_once_with(
        m.PLATFORM_SCP_HOST,
        m.PLATFORM_SCP_PORT,
        ae_title=m.PLATFORM_SCP_AE_TITLE,
        network_timeout=30,
    )


def test_send_sr_releases_on_success():
    """_send_sr calls assoc.release() after a successful send."""
    from ai_vendor_simulator.main import _build_sr, _send_sr

    sr = _build_sr("1.2.3.4")

    mock_assoc = MagicMock()
    mock_assoc.is_established = True
    mock_status = MagicMock()
    mock_status.Status = 0x0000
    mock_assoc.send_c_store.return_value = mock_status

    mock_ae = MagicMock()
    mock_ae.associate.return_value = mock_assoc

    with patch("ai_vendor_simulator.main.AE", return_value=mock_ae):
        _send_sr(sr)

    mock_assoc.release.assert_called_once()


def test_send_sr_logs_error_on_failed_association():
    """_send_sr does not crash when association cannot be established."""
    from ai_vendor_simulator.main import _build_sr, _send_sr

    sr = _build_sr("1.2.3.4")

    mock_assoc = MagicMock()
    mock_assoc.is_established = False

    mock_ae = MagicMock()
    mock_ae.associate.return_value = mock_assoc

    with patch("ai_vendor_simulator.main.AE", return_value=mock_ae):
        _send_sr(sr)  # must not raise

    mock_assoc.send_c_store.assert_not_called()
    mock_assoc.release.assert_not_called()


def test_send_sr_releases_on_non_success_status():
    """_send_sr still calls assoc.release() when C-STORE returns a non-success status."""
    from ai_vendor_simulator.main import _build_sr, _send_sr

    sr = _build_sr("1.2.3.4")

    mock_assoc = MagicMock()
    mock_assoc.is_established = True
    mock_status = MagicMock()
    mock_status.Status = 0xA700
    mock_assoc.send_c_store.return_value = mock_status

    mock_ae = MagicMock()
    mock_ae.associate.return_value = mock_assoc

    with patch("ai_vendor_simulator.main.AE", return_value=mock_ae):
        _send_sr(sr)

    mock_assoc.release.assert_called_once()


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------


def test_handle_store_accumulates_by_connection():
    """handle_store stores datasets keyed by id(assoc)."""
    import ai_vendor_simulator.main as m

    # Reset state
    m._conn_datasets.clear()

    ds1 = MagicMock()
    ds1.StudyInstanceUID = "1.2.3"
    file_meta1 = MagicMock()

    ds2 = MagicMock()
    ds2.StudyInstanceUID = "1.2.3"
    file_meta2 = MagicMock()

    mock_assoc = MagicMock()
    conn_id = id(mock_assoc)

    event1 = MagicMock()
    event1.dataset = ds1
    event1.file_meta = file_meta1
    event1.assoc = mock_assoc

    event2 = MagicMock()
    event2.dataset = ds2
    event2.file_meta = file_meta2
    event2.assoc = mock_assoc

    assert m.handle_store(event1) == 0x0000
    assert m.handle_store(event2) == 0x0000

    assert conn_id in m._conn_datasets
    assert len(m._conn_datasets[conn_id]) == 2

    m._conn_datasets.clear()


def test_handle_conn_close_clears_state_and_spawns_thread():
    """handle_conn_close pops the connection's datasets and spawns a processing thread."""
    import ai_vendor_simulator.main as m

    mock_assoc = MagicMock()
    conn_id = id(mock_assoc)

    ds = MagicMock()
    ds.StudyInstanceUID = "9.8.7.6"

    m._conn_datasets[conn_id] = [ds]

    with patch("ai_vendor_simulator.main.threading.Thread") as mock_thread_cls:
        mock_thread = MagicMock()
        mock_thread_cls.return_value = mock_thread

        event = MagicMock()
        event.assoc = mock_assoc
        m.handle_conn_close(event)

    # State should be cleared for that connection
    assert conn_id not in m._conn_datasets

    # A thread should have been started
    mock_thread.start.assert_called_once()


def test_handle_conn_close_noop_when_no_datasets():
    """handle_conn_close does nothing when connection had no datasets."""
    import ai_vendor_simulator.main as m

    mock_assoc = MagicMock()
    event = MagicMock()
    event.assoc = mock_assoc

    with patch("ai_vendor_simulator.main.threading.Thread") as mock_thread_cls:
        m.handle_conn_close(event)

    mock_thread_cls.assert_not_called()
