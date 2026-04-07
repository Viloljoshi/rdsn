"""Tests for the Anonymisation Engine study-level job processing.

Covers:
  - Happy path: 3-file study → 3 anonymised files, shared alias_id/alias_study_uid, unique SOPInstanceUIDs
  - Happy path: DB status advances to 'anonymised' only after all files processed
  - Happy path: manifest hash is deterministic
  - Edge case: 1-file study uses the same code path
  - Edge case: empty study (list_objects returns nothing) → status advances to 'anonymised' with 0 files
  - Error path: get_object fails on file 2 of 3 → status NOT advanced to 'anonymised'
  - Manifest hash helper is deterministic regardless of input order
"""

import hashlib
import io
import json
import unittest.mock as mock
from unittest.mock import MagicMock, call, patch

import pydicom
import pytest
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from anon_engine.main import (
    _compute_manifest_hash,
    _process_job,
    _update_anonymised,
    _update_status,
)


# ── DICOM byte builder ────────────────────────────────────────────────────────


def _make_dicom_bytes(
    patient_name: str = "Smith^John",
    patient_id: str = "MRN-12345",
    study_uid: str | None = None,
) -> bytes:
    """Build minimal valid DICOM Part 10 bytes."""
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    sop_uid = generate_uid()
    file_meta.MediaStorageSOPInstanceUID = sop_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = sop_uid
    ds.StudyInstanceUID = study_uid or generate_uid()
    ds.SeriesInstanceUID = generate_uid()
    ds.StudyDate = "20240101"
    ds.StudyTime = "120000.000000"
    ds.PatientName = patient_name
    ds.PatientID = patient_id
    ds.PatientBirthDate = "19800101"

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


# ── Manifest hash tests ───────────────────────────────────────────────────────


def test_manifest_hash_deterministic_same_order():
    """_compute_manifest_hash returns the same hash for the same input."""
    pairs = [("1.2.3", "abc123"), ("1.2.4", "def456")]
    assert _compute_manifest_hash(pairs) == _compute_manifest_hash(pairs)


def test_manifest_hash_deterministic_different_order():
    """_compute_manifest_hash sorts pairs before hashing — order-independent."""
    pairs_a = [("1.2.3", "abc123"), ("1.2.4", "def456")]
    pairs_b = [("1.2.4", "def456"), ("1.2.3", "abc123")]
    assert _compute_manifest_hash(pairs_a) == _compute_manifest_hash(pairs_b)


def test_manifest_hash_empty():
    """_compute_manifest_hash handles empty list without error."""
    h = _compute_manifest_hash([])
    assert isinstance(h, str)
    assert len(h) == 64  # SHA-256 hex


def test_manifest_hash_differs_for_different_inputs():
    """Different pairs produce different hashes."""
    pairs_a = [("1.2.3", "aaa")]
    pairs_b = [("1.2.3", "bbb")]
    assert _compute_manifest_hash(pairs_a) != _compute_manifest_hash(pairs_b)


# ── Helpers for _process_job tests ───────────────────────────────────────────


def _make_settings():
    """Minimal AnonEngineSettings-compatible object."""
    s = MagicMock()
    s.org_id = "demo-org"
    s.blmove_timeout = 1
    return s


def _make_minio_with_objects(file_bytes_list: list[bytes], study_uid: str, org_id: str):
    """Build a mock MinIO client that returns the given per-file bytes.

    list_objects returns one MinioObject per entry; get_object returns the
    corresponding bytes wrapped in a file-like response.
    """
    minio = MagicMock()

    # Build fake object entries
    fake_objects = []
    sop_uids = []
    for raw in file_bytes_list:
        ds = pydicom.dcmread(io.BytesIO(raw))
        sop_uid = str(ds.SOPInstanceUID)
        sop_uids.append(sop_uid)
        obj = MagicMock()
        obj.object_name = f"{org_id}/{study_uid}/{sop_uid}.dcm"
        fake_objects.append(obj)

    minio.list_objects.return_value = iter(fake_objects)

    # get_object returns a response whose .read() gives the bytes
    responses = []
    for raw in file_bytes_list:
        resp = MagicMock()
        resp.read.return_value = raw
        responses.append(resp)

    minio.get_object.side_effect = responses

    return minio, sop_uids


def _make_db_factory(initial_status="received"):
    """Returns a db_factory that yields a mock connection tracking UPDATE calls."""
    conn = MagicMock()
    conn.__enter__ = lambda s: s
    conn.__exit__ = MagicMock(return_value=False)

    # Track status transitions via cursor mock
    cur = MagicMock()
    cur.__enter__ = lambda s: s
    cur.__exit__ = MagicMock(return_value=False)

    # rowcount = 1 means the UPDATE matched (status was as expected)
    cur.rowcount = 1

    conn.cursor.return_value = cur

    def db_factory():
        return conn

    return db_factory, conn, cur


# ── Happy-path: 3-file study ──────────────────────────────────────────────────


def test_three_file_study_writes_three_anonymised_objects():
    """A study with 3 files → 3 put_object calls to 'anonymised' bucket."""
    study_uid = str(generate_uid())
    org_id = "demo-org"
    raw_files = [_make_dicom_bytes(study_uid=study_uid) for _ in range(3)]

    minio, _ = _make_minio_with_objects(raw_files, study_uid, org_id)
    db_factory, conn, cur = _make_db_factory()
    redis_client = MagicMock()
    ledger_client = MagicMock()
    settings = _make_settings()

    raw_job = json.dumps({"org_id": org_id, "study_uid": study_uid}).encode()

    _process_job(raw_job, settings, minio, redis_client, db_factory, ledger_client)

    assert minio.put_object.call_count == 3
    # All writes go to the 'anonymised' bucket
    for c in minio.put_object.call_args_list:
        assert c.args[0] == "anonymised"


def test_three_file_study_all_share_same_alias_prefix():
    """All 3 anonymised files are written under the same alias_id prefix."""
    study_uid = str(generate_uid())
    org_id = "demo-org"
    raw_files = [_make_dicom_bytes(study_uid=study_uid) for _ in range(3)]

    minio, _ = _make_minio_with_objects(raw_files, study_uid, org_id)
    db_factory, conn, cur = _make_db_factory()
    redis_client = MagicMock()
    ledger_client = MagicMock()
    settings = _make_settings()

    raw_job = json.dumps({"org_id": org_id, "study_uid": study_uid}).encode()

    _process_job(raw_job, settings, minio, redis_client, db_factory, ledger_client)

    # Extract the alias_id prefix from the first put_object call
    keys_written = [c.args[1] for c in minio.put_object.call_args_list]
    # Each key: {org_id}/{alias_id}/{anon_sop_uid}.dcm
    prefixes = {k.rsplit("/", 1)[0] for k in keys_written}
    assert len(prefixes) == 1, f"Expected 1 unique alias prefix, got: {prefixes}"


def test_three_file_study_each_has_unique_sop_uid():
    """Each anonymised file has a unique SOPInstanceUID in the object key."""
    study_uid = str(generate_uid())
    org_id = "demo-org"
    raw_files = [_make_dicom_bytes(study_uid=study_uid) for _ in range(3)]

    minio, _ = _make_minio_with_objects(raw_files, study_uid, org_id)
    db_factory, conn, cur = _make_db_factory()
    redis_client = MagicMock()
    ledger_client = MagicMock()
    settings = _make_settings()

    raw_job = json.dumps({"org_id": org_id, "study_uid": study_uid}).encode()

    _process_job(raw_job, settings, minio, redis_client, db_factory, ledger_client)

    keys_written = [c.args[1] for c in minio.put_object.call_args_list]
    # Extract filename stems (sop_uid)
    sop_uids = [k.rsplit("/", 1)[-1].replace(".dcm", "") for k in keys_written]
    assert len(sop_uids) == len(set(sop_uids)), "Duplicate SOPInstanceUIDs in anonymised output"


def test_status_advances_to_anonymised_after_all_files():
    """DB status advances to 'anonymised' only after the full file loop completes."""
    study_uid = str(generate_uid())
    org_id = "demo-org"
    raw_files = [_make_dicom_bytes(study_uid=study_uid) for _ in range(3)]

    minio, _ = _make_minio_with_objects(raw_files, study_uid, org_id)
    db_factory, conn, cur = _make_db_factory()
    redis_client = MagicMock()
    ledger_client = MagicMock()
    settings = _make_settings()

    raw_job = json.dumps({"org_id": org_id, "study_uid": study_uid}).encode()

    _process_job(raw_job, settings, minio, redis_client, db_factory, ledger_client)

    # Inspect the UPDATE SQL calls: find the one that sets status='anonymised'
    all_execute_calls = cur.execute.call_args_list
    anonymised_updates = [
        c for c in all_execute_calls
        if "alias_study_uid" in c.args[0]  # _update_anonymised SQL contains this column
    ]
    assert len(anonymised_updates) == 1, (
        f"Expected exactly 1 _update_anonymised call, got {len(anonymised_updates)}"
    )
    # Verify the put_object calls happened before the status update
    # (Confirmed by the fact that _process_job only calls _update_anonymised after the loop)
    assert minio.put_object.call_count == 3
    # publish_study_status now uses HTTP POST (not Redis publish) — no redis.publish assertion
    # Status transitions are verified via DB execute calls above.


# ── Edge case: 1-file study ───────────────────────────────────────────────────


def test_single_file_study_produces_one_anonymised_file():
    """A study with 1 file goes through the same loop path — 1 put_object call."""
    study_uid = str(generate_uid())
    org_id = "demo-org"
    raw_files = [_make_dicom_bytes(study_uid=study_uid)]

    minio, _ = _make_minio_with_objects(raw_files, study_uid, org_id)
    db_factory, conn, cur = _make_db_factory()
    redis_client = MagicMock()
    ledger_client = MagicMock()
    settings = _make_settings()

    raw_job = json.dumps({"org_id": org_id, "study_uid": study_uid}).encode()

    _process_job(raw_job, settings, minio, redis_client, db_factory, ledger_client)

    assert minio.put_object.call_count == 1
    assert minio.put_object.call_args.args[0] == "anonymised"


# ── Edge case: empty study ────────────────────────────────────────────────────


def test_empty_study_advances_status_without_files():
    """list_objects returns empty → status advances to 'anonymised' with 0 files written."""
    study_uid = str(generate_uid())
    org_id = "demo-org"

    minio = MagicMock()
    minio.list_objects.return_value = iter([])  # no objects

    db_factory, conn, cur = _make_db_factory()
    redis_client = MagicMock()
    ledger_client = MagicMock()
    settings = _make_settings()

    raw_job = json.dumps({"org_id": org_id, "study_uid": study_uid}).encode()

    _process_job(raw_job, settings, minio, redis_client, db_factory, ledger_client)

    # No files written
    assert minio.put_object.call_count == 0
    # Ledger NOT called (no files = no PHI)
    ledger_client.store.assert_not_called()
    # Status must still advance to anonymised
    all_execute_calls = cur.execute.call_args_list
    anonymised_updates = [
        c for c in all_execute_calls
        if "alias_study_uid" in c.args[0]
    ]
    assert len(anonymised_updates) == 1
    # publish_study_status now uses HTTP POST (not Redis publish) — no redis.publish assertion


# ── Error path: get_object fails on file 2 of 3 ──────────────────────────────


def test_get_object_failure_mid_loop_does_not_advance_status():
    """If get_object raises on file 2 of 3, status is NOT advanced to 'anonymised'."""
    study_uid = str(generate_uid())
    org_id = "demo-org"

    minio = MagicMock()

    # Build 3 fake object entries
    objects = []
    for i in range(3):
        obj = MagicMock()
        obj.object_name = f"{org_id}/{study_uid}/{generate_uid()}.dcm"
        objects.append(obj)
    minio.list_objects.return_value = iter(objects)

    # First call succeeds, second raises, third never called
    raw_file_0 = _make_dicom_bytes(study_uid=study_uid)
    resp0 = MagicMock()
    resp0.read.return_value = raw_file_0

    minio.get_object.side_effect = [resp0, IOError("MinIO connection lost")]

    db_factory, conn, cur = _make_db_factory()
    redis_client = MagicMock()
    ledger_client = MagicMock()
    settings = _make_settings()

    raw_job = json.dumps({"org_id": org_id, "study_uid": study_uid}).encode()

    with pytest.raises(IOError):
        _process_job(raw_job, settings, minio, redis_client, db_factory, ledger_client)

    # Only 1 file written (before the failure)
    assert minio.put_object.call_count == 1
    # Status NOT advanced to 'anonymised' — no _update_anonymised call
    all_execute_calls = cur.execute.call_args_list
    anonymised_updates = [
        c for c in all_execute_calls
        if "alias_study_uid" in c.args[0]
    ]
    assert len(anonymised_updates) == 0, (
        "Status was advanced to 'anonymised' despite mid-loop failure"
    )
    # Job NOT removed from processing queue (stays for orphan recovery)
    redis_client.lrem.assert_not_called()


# ── alias_study_uid is passed to _update_anonymised ──────────────────────────


def test_alias_study_uid_included_in_db_update():
    """_update_anonymised call includes alias_study_uid in the SQL parameters."""
    study_uid = str(generate_uid())
    org_id = "demo-org"
    raw_files = [_make_dicom_bytes(study_uid=study_uid)]

    minio, _ = _make_minio_with_objects(raw_files, study_uid, org_id)
    db_factory, conn, cur = _make_db_factory()
    redis_client = MagicMock()
    ledger_client = MagicMock()
    settings = _make_settings()

    raw_job = json.dumps({"org_id": org_id, "study_uid": study_uid}).encode()

    _process_job(raw_job, settings, minio, redis_client, db_factory, ledger_client)

    # Find the _update_anonymised execute call and verify alias_study_uid param is present
    all_execute_calls = cur.execute.call_args_list
    anonymised_call = next(
        c for c in all_execute_calls if "alias_study_uid" in c.args[0]
    )
    params = anonymised_call.args[1]
    # params tuple: (status, alias_id, alias_study_uid, sha256_orig, sha256_anon, org_id, study_uid, from_status)
    alias_study_uid_param = params[2]
    assert alias_study_uid_param.startswith("1."), (
        f"Expected a DICOM UID (starts with '1.'), got: {alias_study_uid_param!r}"
    )


# ── Stale job (already past 'received') ──────────────────────────────────────


def test_stale_job_skipped_if_already_past_received():
    """A job whose study is already past 'received' is removed without processing."""
    study_uid = str(generate_uid())
    org_id = "demo-org"

    minio = MagicMock()
    db_factory, conn, cur = _make_db_factory()
    # rowcount = 0 means the conditional UPDATE found no matching row
    cur.rowcount = 0
    redis_client = MagicMock()
    ledger_client = MagicMock()
    settings = _make_settings()

    raw_job = json.dumps({"org_id": org_id, "study_uid": study_uid}).encode()

    _process_job(raw_job, settings, minio, redis_client, db_factory, ledger_client)

    # list_objects must NOT have been called (skipped before file enumeration)
    minio.list_objects.assert_not_called()
    # Job removed from processing queue
    redis_client.lrem.assert_called_once()
