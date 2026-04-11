"""Tests for forward_engine.main — worker loop logic."""

import base64
import json
from contextlib import contextmanager
from unittest.mock import MagicMock, call, patch

import pytest

from forward_engine.main import (
    _check_forwarding_status,
    _download_anonymised_files,
    _handle_failure,
    _load_destination,
    _process_forward_job,
    _recover_orphaned_jobs,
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
    row = _make_dest_row(protocol="rest")
    cursor = MagicMock()
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    cursor.fetchone.return_value = row
    conn = MagicMock()
    conn.cursor.return_value = cursor

    dest = _load_destination(conn, DEST_ID, ORG_ID, _TEST_KEY)
    assert dest is not None
    assert dest["protocol"] == "rest"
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
    # fetchone calls: _load_destination, _check_forwarding_status, _update_forwarded
    dest_row = _make_dest_row(protocol="dicomweb")
    cursor.fetchone.side_effect = [dest_row, ("forwarding",)]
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
    dest_row = _make_dest_row(protocol="rest")
    cursor.fetchone.side_effect = [dest_row, ("forwarding",)]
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

    with patch("forward_engine.main.send_rest", side_effect=Exception("Connection timeout")):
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
    dest_row = _make_dest_row(protocol="rest")
    cursor.fetchone.side_effect = [dest_row, ("forwarding",)]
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

    with patch("forward_engine.main.send_rest", side_effect=Exception("Timeout")):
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
    cursor.fetchone.side_effect = [dest_row, ("forwarding",)]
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
    cursor.fetchone.side_effect = [dest_row, ("forwarding",)]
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
