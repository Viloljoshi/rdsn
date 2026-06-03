"""Tests for ai_vendor_simulator.main — SR generation, SCU send, and handlers."""

import pytest
from unittest.mock import MagicMock, patch


# ---------------------------------------------------------------------------
# SR building
# ---------------------------------------------------------------------------


def test_build_sr_has_correct_sop_class():
    """_build_sr returns a dataset with Basic Text SR SOP class."""
    from pynetdicom.sop_class import BasicTextSRStorage

    from ai_vendor_simulator.main import _build_sr

    sr = _build_sr("1.2.3.4.5", [])
    assert str(sr.SOPClassUID) == str(BasicTextSRStorage)
    assert str(sr.file_meta.MediaStorageSOPClassUID) == str(BasicTextSRStorage)


def test_build_sr_carries_study_uid():
    """_build_sr sets StudyInstanceUID to the provided value."""
    from ai_vendor_simulator.main import _build_sr

    sr = _build_sr("9.8.7.6.5", [])
    assert str(sr.StudyInstanceUID) == "9.8.7.6.5"


def test_build_sr_has_content_sequence():
    """_build_sr includes a ContentSequence item with the mock report text."""
    from ai_vendor_simulator.main import MOCK_REPORT_TEXT, _build_sr

    sr = _build_sr("1.2.3", [])
    assert hasattr(sr, "ContentSequence")
    assert len(sr.ContentSequence) == 1
    item = sr.ContentSequence[0]
    assert item.ValueType == "TEXT"
    assert "demo AI vendor" in item.TextValue
    assert item.TextValue == MOCK_REPORT_TEXT


def test_build_sr_has_unique_sop_instance_uid():
    """Each call to _build_sr generates a fresh SOPInstanceUID."""
    from ai_vendor_simulator.main import _build_sr

    sr1 = _build_sr("1.2.3", [])
    sr2 = _build_sr("1.2.3", [])
    assert str(sr1.SOPInstanceUID) != str(sr2.SOPInstanceUID)


def test_build_sr_modality_is_sr():
    """_build_sr sets Modality to 'SR'."""
    from ai_vendor_simulator.main import _build_sr

    sr = _build_sr("1.2.3", [])
    assert sr.Modality == "SR"


def test_build_sr_has_content_date_and_time():
    """_build_sr includes ContentDate and ContentTime."""
    from ai_vendor_simulator.main import _build_sr

    sr = _build_sr("1.2.3", [])
    assert hasattr(sr, "ContentDate") and sr.ContentDate
    assert hasattr(sr, "ContentTime") and sr.ContentTime


def test_build_sr_carries_patient_from_dataset():
    """_build_sr propagates PatientName and PatientID from the first dataset."""
    import pydicom

    from ai_vendor_simulator.main import _build_sr

    ds = pydicom.Dataset()
    ds.PatientName = "Smith^John"
    ds.PatientID = "PAT123"
    sr = _build_sr("1.2.3", [ds])
    assert str(sr.PatientName) == "Smith^John"
    assert sr.PatientID == "PAT123"


def test_build_sr_falls_back_to_demo_patient_when_no_datasets():
    """_build_sr uses demo defaults when datasets list is empty."""
    from ai_vendor_simulator.main import _build_sr

    sr = _build_sr("1.2.3", [])
    assert "Demo" in str(sr.PatientName) or sr.PatientName == "Demo^Patient"


def test_build_sr_content_item_has_concept_name_code_sequence():
    """Each ContentSequence item has a ConceptNameCodeSequence attribute."""
    from ai_vendor_simulator.main import _build_sr

    sr = _build_sr("1.2.3", [])
    item = sr.ContentSequence[0]
    assert hasattr(item, "ConceptNameCodeSequence")
    assert len(item.ConceptNameCodeSequence) == 1


def test_build_sr_concept_name_has_code_value():
    """ConceptNameCodeSequence[0].CodeValue is set to the DCM Findings code."""
    from ai_vendor_simulator.main import _build_sr

    sr = _build_sr("1.2.3", [])
    concept = sr.ContentSequence[0].ConceptNameCodeSequence[0]
    assert concept.CodeValue == "121070"


def test_build_sr_concept_name_has_coding_scheme_designator():
    """ConceptNameCodeSequence[0].CodingSchemeDesignator is 'DCM'."""
    from ai_vendor_simulator.main import _build_sr

    sr = _build_sr("1.2.3", [])
    concept = sr.ContentSequence[0].ConceptNameCodeSequence[0]
    assert concept.CodingSchemeDesignator == "DCM"


def test_build_sr_concept_name_has_code_meaning():
    """ConceptNameCodeSequence[0].CodeMeaning is a non-empty string."""
    from ai_vendor_simulator.main import _build_sr

    sr = _build_sr("1.2.3", [])
    concept = sr.ContentSequence[0].ConceptNameCodeSequence[0]
    assert isinstance(concept.CodeMeaning, str) and concept.CodeMeaning


def test_build_sr_has_completion_flag():
    """SR dataset has CompletionFlag set to 'COMPLETE'."""
    from ai_vendor_simulator.main import _build_sr

    sr = _build_sr("1.2.3", [])
    assert sr.CompletionFlag == "COMPLETE"


def test_build_sr_has_verification_flag():
    """SR dataset has VerificationFlag set to 'UNVERIFIED'."""
    from ai_vendor_simulator.main import _build_sr

    sr = _build_sr("1.2.3", [])
    assert sr.VerificationFlag == "UNVERIFIED"


# ---------------------------------------------------------------------------
# SR sending
# ---------------------------------------------------------------------------


def test_send_sr_associates_to_platform():
    """_send_sr calls ae.associate with the configured host/port/ae_title."""
    from ai_vendor_simulator import config
    from ai_vendor_simulator.main import _build_sr, _send_sr

    sr = _build_sr("1.2.3.4", [])

    mock_assoc = MagicMock()
    mock_assoc.is_established = True
    mock_status = MagicMock()
    mock_status.Status = 0x0000
    mock_assoc.send_c_store.return_value = mock_status

    mock_ae_instance = MagicMock()
    mock_ae_instance.associate.return_value = mock_assoc

    with patch("ai_vendor_simulator.main.AE", return_value=mock_ae_instance):
        _send_sr(sr)

    mock_ae_instance.associate.assert_called_once_with(
        config.PLATFORM_SCP_HOST,
        config.PLATFORM_SCP_PORT,
        ae_title=config.PLATFORM_SCP_AE_TITLE,
    )


def test_send_sr_releases_on_success():
    """_send_sr calls assoc.release() after a successful send."""
    from ai_vendor_simulator.main import _build_sr, _send_sr

    sr = _build_sr("1.2.3.4", [])

    mock_assoc = MagicMock()
    mock_assoc.is_established = True
    mock_status = MagicMock()
    mock_status.Status = 0x0000
    mock_assoc.send_c_store.return_value = mock_status

    mock_ae_instance = MagicMock()
    mock_ae_instance.associate.return_value = mock_assoc

    with patch("ai_vendor_simulator.main.AE", return_value=mock_ae_instance):
        _send_sr(sr)

    mock_assoc.release.assert_called_once()


def test_send_sr_logs_error_on_failed_association():
    """_send_sr does not crash and does not call send_c_store when not established."""
    from ai_vendor_simulator.main import _build_sr, _send_sr

    sr = _build_sr("1.2.3.4", [])

    mock_assoc = MagicMock()
    mock_assoc.is_established = False

    mock_ae_instance = MagicMock()
    mock_ae_instance.associate.return_value = mock_assoc

    with patch("ai_vendor_simulator.main.AE", return_value=mock_ae_instance):
        _send_sr(sr)  # must not raise

    mock_assoc.send_c_store.assert_not_called()
    mock_assoc.release.assert_not_called()


def test_send_sr_releases_on_non_success_status():
    """_send_sr still calls assoc.release() when C-STORE returns a non-success status."""
    from ai_vendor_simulator.main import _build_sr, _send_sr

    sr = _build_sr("1.2.3.4", [])

    mock_assoc = MagicMock()
    mock_assoc.is_established = True
    mock_status = MagicMock()
    mock_status.Status = 0xA700
    mock_assoc.send_c_store.return_value = mock_status

    mock_ae_instance = MagicMock()
    mock_ae_instance.associate.return_value = mock_assoc

    with patch("ai_vendor_simulator.main.AE", return_value=mock_ae_instance):
        _send_sr(sr)

    mock_assoc.release.assert_called_once()


def test_send_sr_handles_none_status_from_send_c_store():
    """_send_sr does not raise and still releases when send_c_store returns None."""
    from ai_vendor_simulator.main import _build_sr, _send_sr

    sr = _build_sr("1.2.3.4", [])

    mock_assoc = MagicMock()
    mock_assoc.is_established = True
    mock_assoc.send_c_store.return_value = None  # network timeout / connection lost

    mock_ae_instance = MagicMock()
    mock_ae_instance.associate.return_value = mock_assoc

    with patch("ai_vendor_simulator.main.AE", return_value=mock_ae_instance):
        _send_sr(sr)  # must not raise

    mock_assoc.release.assert_called_once()


def test_send_sr_sets_dimse_and_acse_timeouts():
    """_send_sr configures acse_timeout and dimse_timeout on the AE before associating."""
    from ai_vendor_simulator import config
    from ai_vendor_simulator.main import _build_sr, _send_sr

    sr = _build_sr("1.2.3.4", [])

    mock_assoc = MagicMock()
    mock_assoc.is_established = False  # don't need full send path

    mock_ae_instance = MagicMock()
    mock_ae_instance.associate.return_value = mock_assoc

    with patch("ai_vendor_simulator.main.AE", return_value=mock_ae_instance):
        _send_sr(sr)

    assert mock_ae_instance.acse_timeout == config.ACSE_TIMEOUT
    assert mock_ae_instance.dimse_timeout == config.DIMSE_TIMEOUT


# ---------------------------------------------------------------------------
# _process_study
# ---------------------------------------------------------------------------


def test_process_study_builds_and_sends_sr_for_study_uid():
    """_process_study calls _send_sr with an SR carrying the given study_uid."""
    import ai_vendor_simulator.main as m

    sent = []

    with (
        patch("ai_vendor_simulator.main.time.sleep"),
        patch("ai_vendor_simulator.main._send_sr", side_effect=sent.append),
    ):
        m._process_study("9.8.7.6", [MagicMock()])

    assert len(sent) == 1
    sr = sent[0]
    assert str(sr.StudyInstanceUID) == "9.8.7.6"


def test_process_study_logs_error_when_send_raises():
    """_process_study catches and logs exceptions from _send_sr without re-raising."""
    import ai_vendor_simulator.main as m

    with (
        patch("ai_vendor_simulator.main.time.sleep"),
        patch("ai_vendor_simulator.main._send_sr", side_effect=RuntimeError("boom")),
    ):
        m._process_study("1.2.3", [MagicMock()])  # must not raise


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------


def test_handle_store_accumulates_by_connection():
    """handle_store stores datasets keyed by stable connection id."""
    import ai_vendor_simulator.main as m

    m._conn_datasets.clear()
    m._assoc_ids.clear()

    ds1 = MagicMock()
    ds2 = MagicMock()
    mock_assoc = MagicMock()

    event1 = MagicMock()
    event1.dataset = ds1
    event1.file_meta = MagicMock()
    event1.assoc = mock_assoc

    event2 = MagicMock()
    event2.dataset = ds2
    event2.file_meta = MagicMock()
    event2.assoc = mock_assoc

    try:
        assert m.handle_store(event1) == 0x0000
        assert m.handle_store(event2) == 0x0000

        cid = m._conn_id(mock_assoc)
        assert cid in m._conn_datasets
        assert len(m._conn_datasets[cid]) == 2
    finally:
        m._conn_datasets.clear()
        m._assoc_ids.clear()


def test_handle_conn_close_clears_state_and_spawns_thread():
    """handle_conn_close pops the connection's datasets and spawns a processing thread."""
    import ai_vendor_simulator.main as m

    mock_assoc = MagicMock()
    cid = m._conn_id(mock_assoc)

    ds = MagicMock()
    ds.StudyInstanceUID = "9.8.7.6"
    m._conn_datasets[cid] = [ds]

    try:
        with patch("ai_vendor_simulator.main.threading.Thread") as mock_thread_cls:
            mock_thread = MagicMock()
            mock_thread_cls.return_value = mock_thread

            event = MagicMock()
            event.assoc = mock_assoc
            m.handle_conn_close(event)

        assert cid not in m._conn_datasets

        mock_thread.start.assert_called_once()
        call_kwargs = mock_thread_cls.call_args.kwargs
        assert call_kwargs["target"] == m._process_study
        assert call_kwargs["daemon"] is False
        assert call_kwargs["args"][0] == "9.8.7.6"
    finally:
        m._conn_datasets.pop(cid, None)
        m._assoc_ids.data.clear() if hasattr(m._assoc_ids, "data") else None


def test_handle_conn_close_spawns_one_thread_per_study():
    """handle_conn_close groups datasets by StudyInstanceUID — one thread per study."""
    import ai_vendor_simulator.main as m

    mock_assoc = MagicMock()
    cid = m._conn_id(mock_assoc)

    ds_a = MagicMock()
    ds_a.StudyInstanceUID = "study.A"
    ds_b = MagicMock()
    ds_b.StudyInstanceUID = "study.B"
    m._conn_datasets[cid] = [ds_a, ds_b]

    try:
        with patch("ai_vendor_simulator.main.threading.Thread") as mock_thread_cls:
            mock_thread = MagicMock()
            mock_thread_cls.return_value = mock_thread

            event = MagicMock()
            event.assoc = mock_assoc
            m.handle_conn_close(event)

        assert mock_thread_cls.call_count == 2
        study_uids = {c.kwargs["args"][0] for c in mock_thread_cls.call_args_list}
        assert study_uids == {"study.A", "study.B"}
    finally:
        m._conn_datasets.pop(cid, None)


def test_handle_conn_close_noop_when_no_datasets():
    """handle_conn_close does nothing when connection had no datasets."""
    import ai_vendor_simulator.main as m

    mock_assoc = MagicMock()
    event = MagicMock()
    event.assoc = mock_assoc

    with patch("ai_vendor_simulator.main.threading.Thread") as mock_thread_cls:
        m.handle_conn_close(event)

    mock_thread_cls.assert_not_called()


# ---------------------------------------------------------------------------
# _completed list and get_completed()
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=False)
def reset_completed():
    """Clear _completed before and after each test that uses it."""
    import ai_vendor_simulator.main as m

    m._completed.clear()
    yield
    m._completed.clear()


def test_process_study_appends_to_completed_on_success(reset_completed):
    """_process_study appends an sr_sent entry to _completed on success."""
    import ai_vendor_simulator.main as m

    mock_ds = MagicMock()
    mock_ds.Modality = "CT"

    with (
        patch("ai_vendor_simulator.main.time.sleep"),
        patch("ai_vendor_simulator.main._build_sr", return_value=MagicMock()),
        patch("ai_vendor_simulator.main._send_sr"),
    ):
        m._process_study("1.2.3", [mock_ds])

    completed = m.get_completed()
    assert len(completed) == 1
    assert completed[0]["status"] == "sr_sent"
    assert completed[0]["study_uid"] == "1.2.3"
    assert completed[0]["file_count"] == 1


def test_process_study_appends_failed_entry_when_send_raises(reset_completed):
    """_process_study appends a send_failed entry when _send_sr raises."""
    import ai_vendor_simulator.main as m

    with (
        patch("ai_vendor_simulator.main.time.sleep"),
        patch("ai_vendor_simulator.main._build_sr", return_value=MagicMock()),
        patch("ai_vendor_simulator.main._send_sr", side_effect=RuntimeError("boom")),
    ):
        m._process_study("1.2.3", [])  # must not raise

    completed = m.get_completed()
    assert len(completed) == 1
    assert completed[0]["status"] == "send_failed"


def test_get_completed_returns_snapshot_not_reference(reset_completed):
    """get_completed() returns a copy — mutating the result does not affect the store."""
    import ai_vendor_simulator.main as m

    m._completed.append({"study_uid": "x", "file_count": 1, "status": "sr_sent",
                          "timestamp": "t", "modality": "CT"})

    snapshot = m.get_completed()
    snapshot.append({"study_uid": "y", "file_count": 0, "status": "sr_sent",
                     "timestamp": "t", "modality": "MR"})

    assert len(m.get_completed()) == 1


def test_completed_capped_at_max(reset_completed):
    """_completed is trimmed to MAX_COMPLETED after each append."""
    import ai_vendor_simulator.main as m

    # Pre-populate with MAX_COMPLETED entries (200 entries → cap is 200)
    for i in range(201):
        m._completed.append({"study_uid": str(i), "file_count": 1, "status": "sr_sent",
                              "timestamp": "t", "modality": "CT"})

    with (
        patch("ai_vendor_simulator.main.time.sleep"),
        patch("ai_vendor_simulator.main._build_sr", return_value=MagicMock()),
        patch("ai_vendor_simulator.main._send_sr"),
    ):
        m._process_study("new.study", [MagicMock()])

    assert len(m.get_completed()) == m.MAX_COMPLETED


def test_modality_extracted_from_dataset(reset_completed):
    """_process_study records the Modality from the first dataset."""
    import ai_vendor_simulator.main as m

    mock_ds = MagicMock()
    mock_ds.Modality = "CT"

    with (
        patch("ai_vendor_simulator.main.time.sleep"),
        patch("ai_vendor_simulator.main._build_sr", return_value=MagicMock()),
        patch("ai_vendor_simulator.main._send_sr"),
    ):
        m._process_study("1.2.3", [mock_ds])

    assert m.get_completed()[0]["modality"] == "CT"


def test_modality_defaults_to_unknown_when_missing(reset_completed):
    """_process_study records 'UNKNOWN' modality when the dataset has no Modality."""
    import ai_vendor_simulator.main as m

    mock_ds = MagicMock(spec=[])  # spec=[] means no attributes at all

    with (
        patch("ai_vendor_simulator.main.time.sleep"),
        patch("ai_vendor_simulator.main._build_sr", return_value=MagicMock()),
        patch("ai_vendor_simulator.main._send_sr"),
    ):
        m._process_study("1.2.3", [mock_ds])

    assert m.get_completed()[0]["modality"] == "UNKNOWN"
