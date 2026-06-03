"""Tests for forward_engine.main — worker loop logic."""

import base64
import json
from contextlib import contextmanager
from unittest.mock import MagicMock, call, patch

import pytest

import io

import pydicom
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from forward_engine.main import (
    _check_forwarding_status,
    _download_anonymised_files,
    _download_original_files,
    _extract_sop_uid,
    _fire_assurance_alert,
    _handle_failure,
    _load_destination,
    _load_rule_assurance,
    _process_forward_job,
    _recover_orphaned_jobs,
    _update_blocked,
    _update_forwarded,
    _update_forwarding_failed,
)

# ── Test fixtures ──────────────────────────────────────────────────────────────

ORG_ID = "test-org"
ALIAS_ID = "550e8400-e29b-41d4-a716-446655440000"
DEST_ID = 42

# 32-byte AES key used for test encryption/decryption
_TEST_KEY = base64.b64decode("AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=")


def _make_db_conn(status="forwarding", dest_row=None):
    """Build a mock psycopg2 connection + cursor."""
    cursor = MagicMock()
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)

    if dest_row is not None:
        cursor.fetchone.side_effect = [
            (status,),   # _check_forwarding_status
            dest_row,    # _load_destination
        ]
    else:
        cursor.fetchone.return_value = (status,)

    conn = MagicMock()
    conn.__enter__ = lambda s: s
    conn.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cursor
    return conn


def _make_dest_row(protocol="dicomweb", encrypted_credentials=None, credentials_nonce=None):
    """Return a fake DB row for ai_destinations."""
    return (
        DEST_ID,                    # id
        "Test Vendor",              # name
        protocol,                   # protocol
        "https://vendor.example.com",  # endpoint_url
        "AI_AE",                    # ae_title
        "ai-host",                  # host
        11112,                      # port
        encrypted_credentials,      # encrypted_credentials
        credentials_nonce,          # credentials_nonce
        3,                          # retry_max
        30,                         # retry_backoff_seconds
        24,                         # result_timeout_hours
        "webhook",                  # return_method
        True,                       # tls_required
        True,                       # enabled
    )


def _db_factory(conn):
    """Return a factory that always yields the given mock connection."""
    def _factory():
        return conn
    return _factory


def _make_minio_object(name: str) -> MagicMock:
    obj = MagicMock()
    obj.object_name = name
    return obj


def _make_minio_stream(content: bytes) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = content
    resp.close = MagicMock()
    resp.release_conn = MagicMock()
    return resp


# ── _load_destination ─────────────────────────────────────────────────────────


def test_load_destination_returns_none_when_not_found():
    """_load_destination returns None when destination is absent or disabled."""
    cursor = MagicMock()
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    cursor.fetchone.return_value = None
    conn = MagicMock()
    conn.cursor.return_value = cursor

    result = _load_destination(conn, 99, ORG_ID, _TEST_KEY)
    assert result is None


def test_load_destination_returns_dict_with_protocol():
    """_load_destination returns a dict with the destination config."""
    row = _make_dest_row(protocol="dicomweb")
    cursor = MagicMock()
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    cursor.fetchone.return_value = row
    conn = MagicMock()
    conn.cursor.return_value = cursor

    dest = _load_destination(conn, DEST_ID, ORG_ID, _TEST_KEY)
    assert dest is not None
    assert dest["protocol"] == "dicomweb"
    assert dest["name"] == "Test Vendor"
    assert dest["retry_max"] == 3


def test_load_destination_decrypts_credentials():
    """_load_destination decrypts credentials using the encryption key."""
    from shared.crypto import encrypt_phi

    plaintext = b"super-secret-api-key"
    ciphertext, nonce = encrypt_phi(plaintext, _TEST_KEY)

    row = _make_dest_row(encrypted_credentials=ciphertext, credentials_nonce=nonce)
    cursor = MagicMock()
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    cursor.fetchone.return_value = row
    conn = MagicMock()
    conn.cursor.return_value = cursor

    dest = _load_destination(conn, DEST_ID, ORG_ID, _TEST_KEY)
    assert dest["credentials"] == "super-secret-api-key"


def test_load_destination_returns_none_credentials_when_not_set():
    """_load_destination returns credentials=None when no encrypted_credentials."""
    row = _make_dest_row(encrypted_credentials=None, credentials_nonce=None)
    cursor = MagicMock()
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    cursor.fetchone.return_value = row
    conn = MagicMock()
    conn.cursor.return_value = cursor

    dest = _load_destination(conn, DEST_ID, ORG_ID, _TEST_KEY)
    assert dest["credentials"] is None


# ── _check_forwarding_status ──────────────────────────────────────────────────


def test_check_forwarding_status_true_when_forwarding():
    """_check_forwarding_status returns True when study is in 'forwarding' status."""
    cursor = MagicMock()
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    cursor.fetchone.return_value = ("forwarding",)
    conn = MagicMock()
    conn.cursor.return_value = cursor

    assert _check_forwarding_status(conn, ORG_ID, ALIAS_ID) is True


def test_check_forwarding_status_false_when_different_status():
    """_check_forwarding_status returns False for any status other than 'forwarding'."""
    cursor = MagicMock()
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    cursor.fetchone.return_value = ("forwarded",)
    conn = MagicMock()
    conn.cursor.return_value = cursor

    assert _check_forwarding_status(conn, ORG_ID, ALIAS_ID) is False


def test_check_forwarding_status_false_when_no_row():
    """_check_forwarding_status returns False when the study row is absent."""
    cursor = MagicMock()
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    cursor.fetchone.return_value = None
    conn = MagicMock()
    conn.cursor.return_value = cursor

    assert _check_forwarding_status(conn, ORG_ID, ALIAS_ID) is False


# ── _download_anonymised_files ────────────────────────────────────────────────


def test_download_anonymised_files_returns_list_of_bytes():
    """_download_anonymised_files returns raw bytes for each file found."""
    minio = MagicMock()
    obj1 = _make_minio_object(f"anonymised/{ORG_ID}/{ALIAS_ID}/file1.dcm")
    obj2 = _make_minio_object(f"anonymised/{ORG_ID}/{ALIAS_ID}/file2.dcm")
    minio.list_objects.return_value = [obj1, obj2]
    minio.get_object.side_effect = [
        _make_minio_stream(b"DCM_1"),
        _make_minio_stream(b"DCM_2"),
    ]

    result = _download_anonymised_files(minio, ORG_ID, ALIAS_ID)
    assert result == [b"DCM_1", b"DCM_2"]


def test_download_anonymised_files_returns_empty_when_no_files():
    """_download_anonymised_files returns [] when list_objects finds nothing."""
    minio = MagicMock()
    minio.list_objects.return_value = []

    result = _download_anonymised_files(minio, ORG_ID, ALIAS_ID)
    assert result == []


# ── _process_forward_job ──────────────────────────────────────────────────────


def _make_job(retry_count: int = 0) -> tuple[dict, bytes]:
    job = {
        "org_id": ORG_ID,
        "alias_id": ALIAS_ID,
        "destination_id": DEST_ID,
        "retry_count": retry_count,
    }
    return job, json.dumps(job).encode()


def _make_settings():
    settings = MagicMock()
    settings.org_id = ORG_ID
    settings.blmove_timeout = 0
    return settings


def test_status_advances_to_forwarded_on_success():
    """Successful forward transitions study status from forwarding → forwarded."""
    job, raw_job = _make_job()

    # Set up conn with multiple cursor fetchone calls
    cursor = MagicMock()
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    # fetchone calls: _load_destination, _check_forwarding_status, _load_rule_assurance
    dest_row = _make_dest_row(protocol="dicomweb")
    cursor.fetchone.side_effect = [dest_row, ("forwarding",), None]  # None → gate disabled
    conn = MagicMock()
    conn.__enter__ = lambda s: s
    conn.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cursor

    call_count = [0]

    def _factory():
        call_count[0] += 1
        return conn

    minio = MagicMock()
    obj = _make_minio_object(f"anonymised/{ORG_ID}/{ALIAS_ID}/file1.dcm")
    minio.list_objects.return_value = [obj]
    minio.get_object.return_value = _make_minio_stream(b"DCM_BYTES")

    redis = MagicMock()
    audit = MagicMock()
    settings = _make_settings()

    with patch("forward_engine.main.send_dicomweb") as mock_send:
        _process_forward_job(
            job, raw_job, settings, minio, redis, _factory, audit, _TEST_KEY
        )

    mock_send.assert_called_once_with([b"DCM_BYTES"], "https://vendor.example.com", None)
    # Verify an UPDATE was executed containing StudyStatus.forwarded in the params
    executed = [(str(c.args[0]), c.args[1] if len(c.args) > 1 else ()) for c in cursor.execute.call_args_list]
    assert any("UPDATE studies" in sql and "forwarded" in str(params) for sql, params in executed)
    redis.lrem.assert_called_once_with(FORWARD_JOBS_PROCESSING, 1, raw_job)


def test_skips_job_when_destination_not_found():
    """Job is dropped with forwarding_failed when destination not found."""
    job, raw_job = _make_job()

    cursor = MagicMock()
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    cursor.fetchone.return_value = None  # destination not found
    conn = MagicMock()
    conn.__enter__ = lambda s: s
    conn.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cursor

    minio = MagicMock()
    redis = MagicMock()
    audit = MagicMock()
    settings = _make_settings()

    _process_forward_job(
        job, raw_job, settings, minio, redis, _db_factory(conn), audit, _TEST_KEY
    )

    redis.lrem.assert_called_once_with(FORWARD_JOBS_PROCESSING, 1, raw_job)
    # Should have executed UPDATE with forwarding_failed in params
    executed = [(str(c.args[0]), c.args[1] if len(c.args) > 1 else ()) for c in cursor.execute.call_args_list]
    assert any("UPDATE studies" in sql and "forwarding_failed" in str(params) for sql, params in executed)


def test_skips_stale_job_when_not_in_forwarding_status():
    """Job is removed without processing when study is not in 'forwarding' status."""
    job, raw_job = _make_job()

    cursor = MagicMock()
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    dest_row = _make_dest_row()
    cursor.fetchone.side_effect = [dest_row, ("forwarded",)]
    conn = MagicMock()
    conn.__enter__ = lambda s: s
    conn.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cursor

    minio = MagicMock()
    redis = MagicMock()
    audit = MagicMock()
    settings = _make_settings()

    with patch("forward_engine.main.send_dicomweb") as mock_send:
        _process_forward_job(
            job, raw_job, settings, minio, redis, _db_factory(conn), audit, _TEST_KEY
        )

    mock_send.assert_not_called()
    redis.lrem.assert_called_once_with(FORWARD_JOBS_PROCESSING, 1, raw_job)


def test_re_enqueues_on_failure_when_retries_remain():
    """Failed forward re-enqueues with incremented retry_count when under retry_max."""
    job, raw_job = _make_job(retry_count=1)

    cursor = MagicMock()
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    dest_row = _make_dest_row(protocol="dicomweb")
    cursor.fetchone.side_effect = [dest_row, ("forwarding",), None]  # None → gate disabled
    conn = MagicMock()
    conn.__enter__ = lambda s: s
    conn.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cursor

    minio = MagicMock()
    obj = _make_minio_object(f"anonymised/{ORG_ID}/{ALIAS_ID}/file1.dcm")
    minio.list_objects.return_value = [obj]
    minio.get_object.return_value = _make_minio_stream(b"DCM_BYTES")

    redis = MagicMock()
    audit = MagicMock()
    settings = _make_settings()

    with patch("forward_engine.main.send_dicomweb", side_effect=Exception("Connection timeout")):
        with patch("forward_engine.main.time.sleep"):  # skip backoff
            _process_forward_job(
                job, raw_job, settings, minio, redis, _db_factory(conn), audit, _TEST_KEY
            )

    # Should re-enqueue with retry_count=2
    redis.rpush.assert_called_once()
    pushed_payload = json.loads(redis.rpush.call_args.args[1])
    assert pushed_payload["retry_count"] == 2


def test_sets_forwarding_failed_when_retries_exhausted():
    """forwarding_failed status set when retry_count reaches retry_max."""
    job, raw_job = _make_job(retry_count=3)

    cursor = MagicMock()
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    dest_row = _make_dest_row(protocol="dicomweb")
    cursor.fetchone.side_effect = [dest_row, ("forwarding",), None]  # None → gate disabled
    conn = MagicMock()
    conn.__enter__ = lambda s: s
    conn.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cursor

    minio = MagicMock()
    obj = _make_minio_object(f"anonymised/{ORG_ID}/{ALIAS_ID}/file1.dcm")
    minio.list_objects.return_value = [obj]
    minio.get_object.return_value = _make_minio_stream(b"DCM_BYTES")

    redis = MagicMock()
    audit = MagicMock()
    settings = _make_settings()

    with patch("forward_engine.main.send_dicomweb", side_effect=Exception("Timeout")):
        _process_forward_job(
            job, raw_job, settings, minio, redis, _db_factory(conn), audit, _TEST_KEY
        )

    # Should NOT re-enqueue
    redis.rpush.assert_not_called()
    # Should update status to forwarding_failed
    executed = [(str(c.args[0]), c.args[1] if len(c.args) > 1 else ()) for c in cursor.execute.call_args_list]
    assert any("UPDATE studies" in sql and "forwarding_failed" in str(params) for sql, params in executed)
    # Should record audit event
    audit.record.assert_called_once()
    audit_call = audit.record.call_args.kwargs
    assert audit_call["event_type"] == "study_forwarding_failed"
    assert audit_call["outcome"] == "failure"


def test_uses_cstore_egress_for_cstore_protocol():
    """_process_forward_job dispatches to send_cstore for cstore protocol."""
    job, raw_job = _make_job()

    cursor = MagicMock()
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    dest_row = _make_dest_row(protocol="cstore")
    cursor.fetchone.side_effect = [dest_row, ("forwarding",), None]  # None → gate disabled
    conn = MagicMock()
    conn.__enter__ = lambda s: s
    conn.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cursor

    minio = MagicMock()
    obj = _make_minio_object(f"anonymised/{ORG_ID}/{ALIAS_ID}/file1.dcm")
    minio.list_objects.return_value = [obj]
    minio.get_object.return_value = _make_minio_stream(b"DCM_BYTES")

    redis = MagicMock()
    audit = MagicMock()
    settings = _make_settings()

    with patch("forward_engine.main.send_cstore") as mock_cstore:
        _process_forward_job(
            job, raw_job, settings, minio, redis, _db_factory(conn), audit, _TEST_KEY
        )

    mock_cstore.assert_called_once_with([b"DCM_BYTES"], "AI_AE", "ai-host", 11112)


def test_audit_event_logged_on_success():
    """Successful forward records a study_forwarded audit event."""
    job, raw_job = _make_job()

    cursor = MagicMock()
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    dest_row = _make_dest_row(protocol="dicomweb")
    cursor.fetchone.side_effect = [dest_row, ("forwarding",), None]  # None → gate disabled
    conn = MagicMock()
    conn.__enter__ = lambda s: s
    conn.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cursor

    minio = MagicMock()
    obj = _make_minio_object(f"anonymised/{ORG_ID}/{ALIAS_ID}/file1.dcm")
    minio.list_objects.return_value = [obj]
    minio.get_object.return_value = _make_minio_stream(b"DCM_BYTES")

    redis = MagicMock()
    audit = MagicMock()
    settings = _make_settings()

    with patch("forward_engine.main.send_dicomweb"):
        _process_forward_job(
            job, raw_job, settings, minio, redis, _db_factory(conn), audit, _TEST_KEY
        )

    audit.record.assert_called_once()
    call_kwargs = audit.record.call_args.kwargs
    assert call_kwargs["event_type"] == "study_forwarded"
    assert call_kwargs["outcome"] == "success"
    assert call_kwargs["alias_id"] == ALIAS_ID


# ── _recover_orphaned_jobs ────────────────────────────────────────────────────

# Use FORWARD_JOBS_PROCESSING from queue_names
from forward_engine.main import FORWARD_JOBS_PROCESSING


def test_recover_orphaned_jobs_requeues_in_progress_jobs():
    """Orphan in 'forwarding' status is re-queued."""
    raw_job = json.dumps({"org_id": ORG_ID, "alias_id": ALIAS_ID, "destination_id": 1}).encode()
    redis = MagicMock()
    redis.lrange.return_value = [raw_job]

    cursor = MagicMock()
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    cursor.fetchone.return_value = ("forwarding",)
    conn = MagicMock()
    conn.cursor.return_value = cursor

    _recover_orphaned_jobs(redis, _db_factory(conn), ORG_ID)

    redis.lpush.assert_called_once()
    redis.lrem.assert_called_once_with(FORWARD_JOBS_PROCESSING, 1, raw_job)


def test_recover_orphaned_jobs_removes_already_completed_jobs():
    """Orphan in terminal status is removed without re-queuing."""
    raw_job = json.dumps({"org_id": ORG_ID, "alias_id": ALIAS_ID, "destination_id": 1}).encode()
    redis = MagicMock()
    redis.lrange.return_value = [raw_job]

    cursor = MagicMock()
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    cursor.fetchone.return_value = ("forwarded",)
    conn = MagicMock()
    conn.cursor.return_value = cursor

    _recover_orphaned_jobs(redis, _db_factory(conn), ORG_ID)

    redis.lpush.assert_not_called()
    redis.lrem.assert_called_once_with(FORWARD_JOBS_PROCESSING, 1, raw_job)


def test_recover_orphaned_jobs_no_op_when_queue_empty():
    """_recover_orphaned_jobs is a no-op when the processing queue is empty."""
    redis = MagicMock()
    redis.lrange.return_value = []

    _recover_orphaned_jobs(redis, MagicMock(), ORG_ID)

    redis.lpush.assert_not_called()
    redis.lrem.assert_not_called()


# ── Assurance gate helpers ────────────────────────────────────────────────────


def _make_clean_dcm_bytes(
    patient_name: str | None = None,
    patient_id: str | None = None,
    sop_uid: str | None = None,
) -> bytes:
    """Build a minimal valid DICOM Part-10 file for use in gate tests."""
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    file_meta.MediaStorageSOPInstanceUID = sop_uid or generate_uid()
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = sop_uid or generate_uid()
    ds.StudyInstanceUID = generate_uid()
    ds.Modality = "CT"

    if patient_name is not None:
        ds.PatientName = patient_name
    if patient_id is not None:
        ds.PatientID = patient_id

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def _make_conn_with_side_effects(*fetchone_values):
    """Return a mock connection whose cursor.fetchone() returns values in sequence."""
    cursor = MagicMock()
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    cursor.fetchone.side_effect = list(fetchone_values)
    conn = MagicMock()
    conn.__enter__ = lambda s: s
    conn.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cursor
    return conn


def _make_assurance_job_setup(
    assurance_enabled: bool,
    alert_webhook: str | None,
    dcm_files: list[bytes],
    protocol: str = "dicomweb",
):
    """Build the full mock setup for assurance gate tests.

    Returns (job, raw_job, conn_sequence, minio, redis_mock, audit, settings, factory).
    The factory hands out connections in order:
      [0] _load_destination
      [1] _check_forwarding_status
      [2] _load_rule_assurance
      [3] _update_blocked  (only when violations) OR _update_forwarded (on pass + egress)
    """
    job, raw_job = _make_job()
    dest_row = _make_dest_row(protocol=protocol)

    # conn 0: _load_destination
    conn0 = _make_conn_with_side_effects(dest_row)
    # conn 1: _check_forwarding_status
    conn1 = _make_conn_with_side_effects(("forwarding",))
    # conn 2: _load_rule_assurance
    if assurance_enabled:
        conn2 = _make_conn_with_side_effects((True, alert_webhook))
    else:
        conn2 = _make_conn_with_side_effects(None)  # no row → (False, None)
    # conn 3: _update_blocked or _update_forwarded
    conn3 = _make_conn_with_side_effects(None)

    conns = [conn0, conn1, conn2, conn3]
    conn_iter = iter(conns)

    def factory():
        return next(conn_iter)

    minio = MagicMock()
    objs = [_make_minio_object(f"anonymised/{ORG_ID}/{ALIAS_ID}/file{i}.dcm")
            for i in range(len(dcm_files))]
    minio.list_objects.return_value = objs
    minio.get_object.side_effect = [_make_minio_stream(b) for b in dcm_files]

    redis_mock = MagicMock()
    audit = MagicMock()
    settings = _make_settings()

    return job, raw_job, factory, minio, redis_mock, audit, settings


# ── _load_rule_assurance ──────────────────────────────────────────────────────


def test_load_rule_assurance_returns_false_when_no_row():
    """Returns (False, None) when no matching routing rule exists."""
    cursor = MagicMock()
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    cursor.fetchone.return_value = None
    conn = MagicMock()
    conn.cursor.return_value = cursor

    result = _load_rule_assurance(conn, ORG_ID, ALIAS_ID)
    assert result == (False, None)


def test_load_rule_assurance_returns_values_from_row():
    """Returns (True, webhook_url) when a matched rule exists."""
    cursor = MagicMock()
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    cursor.fetchone.return_value = (True, "https://alerts.example.com/hook")
    conn = MagicMock()
    conn.cursor.return_value = cursor

    enabled, url = _load_rule_assurance(conn, ORG_ID, ALIAS_ID)
    assert enabled is True
    assert url == "https://alerts.example.com/hook"


# ── _extract_sop_uid ──────────────────────────────────────────────────────────


def test_extract_sop_uid_returns_uid_from_valid_dicom():
    """_extract_sop_uid parses SOPInstanceUID from valid DICOM bytes."""
    sop_uid = "1.2.3.4.5.6.7.8.9"
    dcm_bytes = _make_clean_dcm_bytes(sop_uid=sop_uid)
    assert _extract_sop_uid(dcm_bytes) == sop_uid


def test_extract_sop_uid_returns_unknown_for_garbage():
    """_extract_sop_uid returns 'unknown' when bytes are not valid DICOM."""
    assert _extract_sop_uid(b"not-a-dicom-file") == "unknown"


# ── _fire_assurance_alert ─────────────────────────────────────────────────────


def test_fire_assurance_alert_posts_json():
    """_fire_assurance_alert POSTs payload to the webhook URL."""
    with patch("forward_engine.main.httpx.Client") as mock_client_cls:
        mock_client = MagicMock()
        mock_client_cls.return_value.__enter__ = lambda s: mock_client
        mock_client_cls.return_value.__exit__ = MagicMock(return_value=False)

        _fire_assurance_alert("https://example.com/hook", {"key": "value"})

    mock_client.post.assert_called_once_with("https://example.com/hook", json={"key": "value"})


def test_fire_assurance_alert_swallows_exception():
    """_fire_assurance_alert never raises, even on network error."""
    with patch("forward_engine.main.httpx.Client") as mock_client_cls:
        mock_client_cls.side_effect = Exception("network error")
        # Must not raise
        _fire_assurance_alert("https://example.com/hook", {"key": "value"})


# ── Assurance gate integration tests ─────────────────────────────────────────


def test_process_job_assurance_disabled():
    """Assurance gate is skipped and egress called when assurance_enabled=False."""
    clean_dcm = _make_clean_dcm_bytes()
    job, raw_job, factory, minio, redis_mock, audit, settings = _make_assurance_job_setup(
        assurance_enabled=False,
        alert_webhook=None,
        dcm_files=[clean_dcm],
    )

    with patch("forward_engine.main.send_dicomweb") as mock_send:
        _process_forward_job(
            job, raw_job, settings, minio, redis_mock, factory, audit, _TEST_KEY
        )

    # Egress must be called
    mock_send.assert_called_once()
    # No assurance audit events
    called_event_types = [c.kwargs["event_type"] for c in audit.record.call_args_list]
    assert "assurance_blocked" not in called_event_types
    assert "assurance_passed" not in called_event_types


def test_process_job_assurance_passes():
    """Clean files with assurance_enabled=True → assurance_passed audit event, egress called."""
    clean_dcm = _make_clean_dcm_bytes()
    job, raw_job, factory, minio, redis_mock, audit, settings = _make_assurance_job_setup(
        assurance_enabled=True,
        alert_webhook=None,
        dcm_files=[clean_dcm],
    )

    with patch("forward_engine.main.send_dicomweb") as mock_send:
        _process_forward_job(
            job, raw_job, settings, minio, redis_mock, factory, audit, _TEST_KEY
        )

    # Egress must be called
    mock_send.assert_called_once()
    # assurance_passed audit event recorded
    called_event_types = [c.kwargs["event_type"] for c in audit.record.call_args_list]
    assert "assurance_passed" in called_event_types
    assert "assurance_blocked" not in called_event_types


def test_process_job_assurance_blocks_on_violation():
    """One SOP with PHI violation → blocked status, assurance_blocked audit event, no egress."""
    dirty_dcm = _make_clean_dcm_bytes(patient_name="Smith^John", patient_id="MRN-001")
    job, raw_job, factory, minio, redis_mock, audit, settings = _make_assurance_job_setup(
        assurance_enabled=True,
        alert_webhook=None,
        dcm_files=[dirty_dcm],
    )

    with patch("forward_engine.main.send_dicomweb") as mock_send:
        _process_forward_job(
            job, raw_job, settings, minio, redis_mock, factory, audit, _TEST_KEY
        )

    # Egress must NOT be called
    mock_send.assert_not_called()
    # lrem must be called to remove from processing queue
    redis_mock.lrem.assert_called_once_with(FORWARD_JOBS_PROCESSING, 1, raw_job)
    # assurance_blocked audit event recorded
    called_event_types = [c.kwargs["event_type"] for c in audit.record.call_args_list]
    assert "assurance_blocked" in called_event_types
    assert "assurance_passed" not in called_event_types


def test_process_job_assurance_blocks_entire_study():
    """First SOP clean, second has violation → entire study blocked."""
    clean_dcm = _make_clean_dcm_bytes()
    dirty_dcm = _make_clean_dcm_bytes(patient_name="Doe^Jane")

    # Need 5 connections now: load_dest, check_status, load_rule, update_blocked + extra for update
    dest_row = _make_dest_row(protocol="dicomweb")
    conn0 = _make_conn_with_side_effects(dest_row)
    conn1 = _make_conn_with_side_effects(("forwarding",))
    conn2 = _make_conn_with_side_effects((True, None))
    conn3 = _make_conn_with_side_effects(None)  # _update_blocked

    conns = iter([conn0, conn1, conn2, conn3])

    job, raw_job = _make_job()
    minio = MagicMock()
    objs = [
        _make_minio_object(f"anonymised/{ORG_ID}/{ALIAS_ID}/file0.dcm"),
        _make_minio_object(f"anonymised/{ORG_ID}/{ALIAS_ID}/file1.dcm"),
    ]
    minio.list_objects.return_value = objs
    minio.get_object.side_effect = [
        _make_minio_stream(clean_dcm),
        _make_minio_stream(dirty_dcm),
    ]

    redis_mock = MagicMock()
    audit = MagicMock()
    settings = _make_settings()

    with patch("forward_engine.main.send_dicomweb") as mock_send:
        _process_forward_job(
            job, raw_job, settings, minio, redis_mock,
            lambda: next(conns), audit, _TEST_KEY
        )

    mock_send.assert_not_called()
    called_event_types = [c.kwargs["event_type"] for c in audit.record.call_args_list]
    assert "assurance_blocked" in called_event_types

    # The blocked audit event metadata should list violations for the dirty SOP
    blocked_call = next(c for c in audit.record.call_args_list
                        if c.kwargs["event_type"] == "assurance_blocked")
    assert blocked_call.kwargs["metadata"]["violations_by_sop"]


def test_process_job_assurance_alert_fired():
    """Violation with alert_url set → _fire_assurance_alert called."""
    dirty_dcm = _make_clean_dcm_bytes(patient_name="Alert^Test")
    alert_url = "https://webhook.example.com/alert"
    job, raw_job, factory, minio, redis_mock, audit, settings = _make_assurance_job_setup(
        assurance_enabled=True,
        alert_webhook=alert_url,
        dcm_files=[dirty_dcm],
    )

    with patch("forward_engine.main._fire_assurance_alert") as mock_alert:
        with patch("forward_engine.main.send_dicomweb"):
            _process_forward_job(
                job, raw_job, settings, minio, redis_mock, factory, audit, _TEST_KEY
            )

    mock_alert.assert_called_once()
    alert_call_args = mock_alert.call_args
    assert alert_call_args.args[0] == alert_url
    payload = alert_call_args.args[1]
    assert payload["alias_id"] == ALIAS_ID
    assert payload["org_id"] == ORG_ID
    assert "violations_by_sop" in payload
    assert "PHI found" in payload["summary"]


def test_process_job_assurance_alert_exception_swallowed():
    """_fire_assurance_alert raising does not crash the job — study is still blocked."""
    dirty_dcm = _make_clean_dcm_bytes(patient_name="Crash^Test")
    alert_url = "https://crash.example.com/hook"
    job, raw_job, factory, minio, redis_mock, audit, settings = _make_assurance_job_setup(
        assurance_enabled=True,
        alert_webhook=alert_url,
        dcm_files=[dirty_dcm],
    )

    with patch("forward_engine.main._fire_assurance_alert", side_effect=Exception("boom")):
        with patch("forward_engine.main.send_dicomweb") as mock_send:
            # Must not raise
            _process_forward_job(
                job, raw_job, settings, minio, redis_mock, factory, audit, _TEST_KEY
            )

    mock_send.assert_not_called()
    called_event_types = [c.kwargs["event_type"] for c in audit.record.call_args_list]
    assert "assurance_blocked" in called_event_types


def test_process_job_no_matched_rule():
    """Gate skipped when study has no matched rule (load_rule_assurance returns False, None)."""
    clean_dcm = _make_clean_dcm_bytes()
    job, raw_job, factory, minio, redis_mock, audit, settings = _make_assurance_job_setup(
        assurance_enabled=False,
        alert_webhook=None,
        dcm_files=[clean_dcm],
    )

    with patch("forward_engine.main.send_dicomweb") as mock_send:
        _process_forward_job(
            job, raw_job, settings, minio, redis_mock, factory, audit, _TEST_KEY
        )

    # Gate skipped → egress called
    mock_send.assert_called_once()
    called_event_types = [c.kwargs["event_type"] for c in audit.record.call_args_list]
    assert "assurance_blocked" not in called_event_types
    assert "assurance_passed" not in called_event_types


# ── _download_original_files ──────────────────────────────────────────────────


def test_download_original_files_reads_from_originals_bucket():
    """_download_original_files reads from originals/ bucket using study_uid prefix."""
    content = b"dicom-bytes"
    minio = MagicMock()
    obj = _make_minio_object(f"originals/{ORG_ID}/1.2.3.4/sop1.dcm")
    minio.list_objects.return_value = [obj]
    minio.get_object.return_value = _make_minio_stream(content)

    result = _download_original_files(minio, ORG_ID, "1.2.3.4")

    minio.list_objects.assert_called_once_with(
        "originals", prefix=f"{ORG_ID}/1.2.3.4/", recursive=True
    )
    assert result == [content]


def test_download_original_files_returns_empty_when_no_files():
    """_download_original_files returns [] when no objects found."""
    minio = MagicMock()
    minio.list_objects.return_value = []

    result = _download_original_files(minio, ORG_ID, "1.2.3.4")
    assert result == []


# ── verify_mode in _process_forward_job ──────────────────────────────────────


def _make_verify_mode_job_setup(dcm_files: list[bytes], protocol: str = "dicomweb"):
    """Build mock setup for verify_mode=True forward job tests.

    verify_mode jobs skip _load_rule_assurance, reading originals instead.
    Connection sequence:
      [0] _load_destination
      [1] _check_forwarding_status
      [2] _update_forwarded (on success)
    """
    study_uid = "1.2.999.study"
    job = {
        "org_id": ORG_ID,
        "alias_id": ALIAS_ID,
        "destination_id": DEST_ID,
        "retry_count": 0,
        "verify_mode": True,
        "study_uid": study_uid,
    }
    raw_job = json.dumps(job).encode()
    dest_row = _make_dest_row(protocol=protocol)

    conn0 = _make_conn_with_side_effects(dest_row)
    conn1 = _make_conn_with_side_effects(("forwarding",))
    conn2 = _make_conn_with_side_effects(None)  # _update_forwarded

    conns = [conn0, conn1, conn2]
    conn_iter = iter(conns)

    def factory():
        return next(conn_iter)

    minio = MagicMock()
    objs = [_make_minio_object(f"originals/{ORG_ID}/{study_uid}/file{i}.dcm")
            for i in range(len(dcm_files))]
    minio.list_objects.return_value = objs
    minio.get_object.side_effect = [_make_minio_stream(b) for b in dcm_files]

    redis_mock = MagicMock()
    audit = MagicMock()
    settings = _make_settings()

    return job, raw_job, factory, minio, redis_mock, audit, settings


def test_verify_mode_reads_from_originals_bucket():
    """verify_mode=True reads files from originals/ bucket (not anonymised/)."""
    clean_dcm = _make_clean_dcm_bytes()
    job, raw_job, factory, minio, redis_mock, audit, settings = _make_verify_mode_job_setup(
        dcm_files=[clean_dcm],
    )

    with patch("forward_engine.main.send_dicomweb"):
        _process_forward_job(job, raw_job, settings, minio, redis_mock, factory, audit, _TEST_KEY)

    # Must have listed originals/, NOT anonymised/
    list_call_args = minio.list_objects.call_args
    assert list_call_args[0][0] == "originals"
    assert job["study_uid"] in list_call_args[1]["prefix"]


def test_verify_mode_skips_assurance_gate():
    """verify_mode=True bypasses the assurance gate entirely — no _load_rule_assurance call."""
    clean_dcm = _make_clean_dcm_bytes()
    job, raw_job, factory, minio, redis_mock, audit, settings = _make_verify_mode_job_setup(
        dcm_files=[clean_dcm],
    )

    with patch("forward_engine.main.send_dicomweb"):
        with patch("forward_engine.main._load_rule_assurance") as mock_gate:
            _process_forward_job(job, raw_job, settings, minio, redis_mock, factory, audit, _TEST_KEY)

    # Assurance gate must not be called in verify_mode
    mock_gate.assert_not_called()
    called_event_types = [c.kwargs["event_type"] for c in audit.record.call_args_list]
    assert "assurance_blocked" not in called_event_types
    assert "assurance_passed" not in called_event_types


def test_verify_mode_forwards_successfully():
    """verify_mode=True: clean originals are forwarded and status advances to forwarded."""
    clean_dcm = _make_clean_dcm_bytes()
    job, raw_job, factory, minio, redis_mock, audit, settings = _make_verify_mode_job_setup(
        dcm_files=[clean_dcm],
    )

    with patch("forward_engine.main.send_dicomweb") as mock_send:
        _process_forward_job(job, raw_job, settings, minio, redis_mock, factory, audit, _TEST_KEY)

    mock_send.assert_called_once()
    called_event_types = [c.kwargs["event_type"] for c in audit.record.call_args_list]
    assert "study_forwarded" in called_event_types
