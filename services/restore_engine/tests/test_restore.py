"""Tests for the DICOM PHI re-injection functions.

Uses synthetic pydicom Datasets — no real DICOM files.

restore_phi tests verify:
  - PatientName is re-injected after restore_phi()
  - Multiple PHI tags (PatientName, PatientID, PatientBirthDate) are re-injected
  - Restored bytes are valid DICOM (readable by pydicom.dcmread)
  - Unknown DICOM keywords in phi_tags are silently skipped
  - A tag not present in the processed file is added by restore_phi()
  - Garbage bytes raise pydicom.errors.InvalidDicomError
  - Restored bytes differ from input (PHI was actually re-injected)

restore_phi_zip tests verify:
  - Happy path: ZIP with 3 .dcm files → 3 restored (entry_name, bytes) pairs
  - Partial failure: ZIP with 1 valid + 1 corrupt → valid restored, error logged
  - Empty ZIP → empty list returned (no crash)
  - Security: path-traversal entry name stripped to basename only
  - Directory entries (empty name after sanitisation) are skipped
"""

import io
import json
import zipfile

import pydicom
import pytest
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from restore_engine.restore import restore_phi, restore_phi_zip


# ── Helpers ──────────────────────────────────────────────────────────────────


def _make_anonymised_dicom_bytes(patient_name: str = "ANON") -> bytes:
    """Build minimal anonymised DICOM bytes — structural tags only, no PHI."""
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"  # CT Image Storage
    sop_uid = generate_uid()
    file_meta.MediaStorageSOPInstanceUID = sop_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)

    # Mandatory structural tags — no PHI (overridable for test variety)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = sop_uid
    ds.StudyInstanceUID = generate_uid()
    ds.SeriesInstanceUID = generate_uid()
    ds.PatientName = patient_name

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def _make_zip(entries: dict[str, bytes]) -> bytes:
    """Build an in-memory ZIP from {name: bytes} dict."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_STORED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


# ── restore_phi tests ─────────────────────────────────────────────────────────


def test_restore_phi_reinjects_patient_name():
    """restore_phi on an anonymised DICOM with phi_tags containing PatientName
    results in PatientName being set correctly."""
    processed = _make_anonymised_dicom_bytes()
    phi_tags = {"PatientName": "Smith^John"}

    restored = restore_phi(processed, phi_tags)

    ds = pydicom.dcmread(io.BytesIO(restored))
    assert str(ds.PatientName) == "Smith^John"


def test_restore_phi_reinjects_multiple_tags():
    """PatientName, PatientID, and PatientBirthDate are all re-injected."""
    processed = _make_anonymised_dicom_bytes()
    phi_tags = {
        "PatientName": "Doe^Jane",
        "PatientID": "MRN-99999",
        "PatientBirthDate": "19750615",
    }

    restored = restore_phi(processed, phi_tags)

    ds = pydicom.dcmread(io.BytesIO(restored))
    assert str(ds.PatientName) == "Doe^Jane"
    assert ds.PatientID == "MRN-99999"
    assert ds.PatientBirthDate == "19750615"


def test_restored_dicom_is_valid():
    """Result bytes can be read back with pydicom.dcmread without error."""
    processed = _make_anonymised_dicom_bytes()
    phi_tags = {"PatientName": "Test^Patient", "PatientID": "MRN-001"}

    restored = restore_phi(processed, phi_tags)

    # Must not raise
    ds = pydicom.dcmread(io.BytesIO(restored))
    assert ds is not None


def test_restore_phi_unknown_keyword_skipped():
    """phi_tags with an unknown DICOM keyword does not crash restore_phi."""
    processed = _make_anonymised_dicom_bytes()
    phi_tags = {
        "NotADicomKeyword": "some_value",
        "PatientName": "Smith^John",
    }

    # Must not raise
    restored = restore_phi(processed, phi_tags)

    ds = pydicom.dcmread(io.BytesIO(restored))
    assert str(ds.PatientName) == "Smith^John"


def test_restore_phi_tag_not_in_file_is_added():
    """phi_tags includes a tag not present in the processed file; it gets added."""
    processed = _make_anonymised_dicom_bytes()

    # Confirm PatientID is not present in the anonymised file
    ds_before = pydicom.dcmread(io.BytesIO(processed))
    assert not hasattr(ds_before, "PatientID") or ds_before.get("PatientID") is None

    phi_tags = {"PatientID": "MRN-55555"}

    restored = restore_phi(processed, phi_tags)

    ds_after = pydicom.dcmread(io.BytesIO(restored))
    assert ds_after.PatientID == "MRN-55555"


def test_restore_phi_raises_on_invalid_dicom():
    """Passing garbage bytes raises pydicom.errors.InvalidDicomError."""
    garbage = b"this is not a dicom file at all"
    phi_tags = {"PatientName": "Smith^John"}

    with pytest.raises(pydicom.errors.InvalidDicomError):
        restore_phi(garbage, phi_tags)


def test_restored_bytes_differ_from_input():
    """Result bytes differ from input — PHI was actually re-injected."""
    processed = _make_anonymised_dicom_bytes()
    phi_tags = {"PatientName": "Smith^John", "PatientID": "MRN-12345"}

    restored = restore_phi(processed, phi_tags)

    assert restored != processed


# ── restore_phi_zip tests ─────────────────────────────────────────────────────


def test_restore_phi_zip_happy_path_three_files():
    """ZIP with 3 valid .dcm files → 3 (entry_name, restored_bytes) pairs returned."""
    phi_tags = {"PatientName": "Zip^Patient", "PatientID": "MRN-ZIP"}

    dcm1 = _make_anonymised_dicom_bytes()
    dcm2 = _make_anonymised_dicom_bytes()
    dcm3 = _make_anonymised_dicom_bytes()

    zip_bytes = _make_zip({
        "slice_001.dcm": dcm1,
        "slice_002.dcm": dcm2,
        "slice_003.dcm": dcm3,
    })

    results = restore_phi_zip(zip_bytes, phi_tags)

    assert len(results) == 3
    names = {name for name, _ in results}
    assert names == {"slice_001.dcm", "slice_002.dcm", "slice_003.dcm"}

    for name, data in results:
        ds = pydicom.dcmread(io.BytesIO(data))
        assert str(ds.PatientName) == "Zip^Patient"
        assert ds.PatientID == "MRN-ZIP"


def test_restore_phi_zip_partial_failure_continues(caplog):
    """ZIP with 1 valid file and 1 corrupt .dcm → valid file restored, error logged."""
    import logging

    phi_tags = {"PatientName": "Partial^Test"}

    good_dcm = _make_anonymised_dicom_bytes()
    corrupt_dcm = b"this is not valid dicom data at all"

    zip_bytes = _make_zip({
        "good.dcm": good_dcm,
        "corrupt.dcm": corrupt_dcm,
    })

    with caplog.at_level(logging.ERROR, logger="restore_engine.restore"):
        results = restore_phi_zip(zip_bytes, phi_tags)

    # Only the valid file should be in the result
    assert len(results) == 1
    name, data = results[0]
    assert name == "good.dcm"
    ds = pydicom.dcmread(io.BytesIO(data))
    assert str(ds.PatientName) == "Partial^Test"

    # Error must have been logged for the corrupt file
    assert any("corrupt.dcm" in record.message for record in caplog.records)


def test_restore_phi_zip_empty_zip(caplog):
    """Empty ZIP → returns empty list, warning logged, no crash."""
    import logging

    phi_tags = {"PatientName": "Empty^Test"}
    zip_bytes = _make_zip({})

    with caplog.at_level(logging.WARNING, logger="restore_engine.restore"):
        results = restore_phi_zip(zip_bytes, phi_tags)

    assert results == []
    assert any("no entries" in record.message.lower() for record in caplog.records)


def test_restore_phi_zip_path_traversal_stripped():
    """Entry name '../../org/study/malicious.dcm' is sanitised to 'malicious.dcm'."""
    phi_tags = {"PatientName": "Security^Test"}

    dcm = _make_anonymised_dicom_bytes()
    zip_bytes = _make_zip({"../../org/study/malicious.dcm": dcm})

    results = restore_phi_zip(zip_bytes, phi_tags)

    assert len(results) == 1
    name, _ = results[0]
    # Path traversal components must be stripped — only the basename remains
    assert name == "malicious.dcm"
    assert ".." not in name
    assert "/" not in name


def test_restore_phi_zip_directory_entry_skipped():
    """ZIP entries that are directory entries (name becomes empty after sanitisation) are skipped."""
    phi_tags = {"PatientName": "Dir^Test"}

    dcm = _make_anonymised_dicom_bytes()
    # Add a directory entry (trailing slash) alongside a valid file
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w") as zf:
        # Directory entry: name ends with '/', produces empty basename
        zf.mkdir("subdir/")
        zf.writestr("valid.dcm", dcm)
    zip_bytes = buf.getvalue()

    results = restore_phi_zip(zip_bytes, phi_tags)

    # Only the valid file should be processed; directory entry skipped silently
    assert len(results) == 1
    assert results[0][0] == "valid.dcm"


# ── _process_job dispatch tests ────────────────────────────────────────────────


def test_process_job_legacy_skipped(caplog):
    """Job with s3_key only (no zip_s3_key) → warning logged, job removed from queue, no crash."""
    import json
    import logging
    from unittest.mock import MagicMock, patch

    from restore_engine.main import _process_job

    raw_job = json.dumps({
        "org_id": "org1",
        "alias_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
        "s3_key": "processed/org1/some-alias.dcm",
        "actor": "test",
    }).encode()

    mock_redis = MagicMock()
    settings = MagicMock()

    with caplog.at_level(logging.WARNING, logger="restore_engine.main"):
        _process_job(
            raw_job=raw_job,
            settings=settings,
            minio_client=MagicMock(),
            redis_client=mock_redis,
            db_factory=MagicMock(),
            ledger_client=MagicMock(),
            audit_client=MagicMock(),
        )

    # Must log a warning containing the key phrase (case-insensitive)
    assert any(
        "legacy per-file restore job skipped" in record.message.lower()
        for record in caplog.records
    )
    # Job must be removed from the processing queue
    mock_redis.lrem.assert_called_once_with("restore_jobs_processing", 1, raw_job)


def test_process_job_zip_dispatched():
    """Job with zip_s3_key is dispatched to ZIP restore path (get_object called)."""
    import json
    from unittest.mock import MagicMock, patch

    from restore_engine.main import _process_job

    alias_id = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    org_id = "org1"

    raw_job = json.dumps({
        "org_id": org_id,
        "alias_id": alias_id,
        "zip_s3_key": f"processed/{org_id}/{alias_id}/restore.zip",
        "actor": "test",
    }).encode()

    # Build a real 3-file ZIP for the mock to return
    phi_tags = {"PatientName": "Dispatch^Test"}
    zip_bytes = _make_zip({
        "a.dcm": _make_anonymised_dicom_bytes(),
        "b.dcm": _make_anonymised_dicom_bytes(),
        "c.dcm": _make_anonymised_dicom_bytes(),
    })

    mock_response = MagicMock()
    mock_response.read.return_value = zip_bytes

    mock_minio = MagicMock()
    mock_minio.get_object.return_value = mock_response

    mock_redis = MagicMock()

    # DB: returns study_instance_uid, restoring status, sha256_original; rowcount=1 satisfies _update_restored guard
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_cursor.fetchone.side_effect = [
        ("1.2.3.4.5",),    # study_instance_uid lookup (new)
        ("restoring",),    # _update_to_restoring
        ("abc123",),       # _get_sha256_original
    ]
    mock_cursor.rowcount = 1
    mock_cursor.__enter__ = lambda s: s
    mock_cursor.__exit__ = MagicMock(return_value=False)
    mock_conn.__enter__ = lambda s: s
    mock_conn.__exit__ = MagicMock(return_value=False)
    mock_conn.cursor.return_value = mock_cursor

    import contextlib
    mock_db_factory = MagicMock(return_value=mock_conn)

    mock_ledger = MagicMock()
    mock_ledger.lookup.return_value = phi_tags

    mock_audit = MagicMock()
    settings = MagicMock()

    _process_job(
        raw_job=raw_job,
        settings=settings,
        minio_client=mock_minio,
        redis_client=mock_redis,
        db_factory=mock_db_factory,
        ledger_client=mock_ledger,
        audit_client=mock_audit,
    )

    # get_object must have been called with the ZIP key
    mock_minio.get_object.assert_called_once_with(
        "processed", f"processed/{org_id}/{alias_id}/restore.zip"
    )
    # put_object must have been called 3 times (one per restored file)
    assert mock_minio.put_object.call_count == 3
    # All dest keys must include the restored/ prefix
    for call in mock_minio.put_object.call_args_list:
        dest_key = call.args[1]
        assert f"processed/{org_id}/{alias_id}/restored/" in dest_key
    # publish_study_status now uses HTTP POST (not Redis publish) — no redis.publish assertion
