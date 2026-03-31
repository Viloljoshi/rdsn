"""Tests for the DICOM SCP C-STORE handler.

All external dependencies (MinIO, Redis, psycopg2) are mocked — these tests
verify handler logic in isolation. The integration test (SCP + real MinIO +
real Valkey + storescu) is deferred to the demo smoke test (Unit 12a).
"""

import json
import uuid
from unittest.mock import MagicMock

import pytest

from dicom_scp.config import DicomScpSettings
from dicom_scp.handler import (
    STATUS_CANNOT_UNDERSTAND,
    STATUS_OUT_OF_RESOURCES,
    STATUS_SUCCESS,
    make_store_handler,
)

STUDY_UID = "1.2.840.10008.5.1.4.1.1.2.1.20240101120000"
ORG_ID = "demo-org"
SAMPLE_BYTES = b"DICM" + b"\x00" * 128  # minimal fake DICOM bytes


# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def settings(monkeypatch):
    monkeypatch.setenv("MINIO_ACCESS_KEY", "minioadmin")
    monkeypatch.setenv("MINIO_SECRET_KEY", "miniopassword")
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost/test")
    monkeypatch.setenv("REDIS_URL", "redis://:testpassword@localhost:6379/0")
    return DicomScpSettings(
        org_id=ORG_ID,
        dicom_max_file_mb=10,
    )


@pytest.fixture
def minio_mock():
    m = MagicMock()
    m.put_object.return_value = None
    return m


@pytest.fixture
def redis_mock():
    r = MagicMock()
    r.rpush.return_value = 1
    return r


@pytest.fixture
def db_factory_mock():
    conn = MagicMock()
    # psycopg2 connection is a context manager (with conn:)
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    # cursor is also a context manager (with conn.cursor() as cur:)
    cursor = MagicMock()
    cursor.__enter__ = MagicMock(return_value=cursor)
    cursor.__exit__ = MagicMock(return_value=False)
    conn.cursor.return_value = cursor
    factory = MagicMock(return_value=conn)
    return factory


def _make_event(study_uid=STUDY_UID, encoded_bytes=SAMPLE_BYTES, raise_on_encode=False,
                missing_study_uid=False):
    event = MagicMock()
    if raise_on_encode:
        event.encoded_dataset.side_effect = RuntimeError("simulated encode failure")
    else:
        event.encoded_dataset.return_value = encoded_bytes
    if missing_study_uid:
        del event.dataset.StudyInstanceUID  # AttributeError on access
        type(event.dataset).StudyInstanceUID = property(
            lambda self: (_ for _ in ()).throw(AttributeError("StudyInstanceUID missing"))
        )
    else:
        event.dataset.StudyInstanceUID = study_uid
    return event


# ── Happy path ────────────────────────────────────────────────────────────────


def test_happy_path_returns_success(settings, minio_mock, redis_mock, db_factory_mock):
    """Successful C-STORE returns 0x0000 and writes to MinIO + DB + Valkey."""
    handler = make_store_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event()

    result = handler(event)

    assert result == STATUS_SUCCESS


def test_happy_path_writes_correct_minio_key(settings, minio_mock, redis_mock, db_factory_mock):
    """MinIO key follows {org_id}/{study_uid}.dcm convention in the originals bucket."""
    handler = make_store_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event()

    handler(event)

    minio_mock.put_object.assert_called_once()
    bucket, key = minio_mock.put_object.call_args[0][0], minio_mock.put_object.call_args[0][1]
    assert bucket == "originals"
    assert key == f"{ORG_ID}/{STUDY_UID}.dcm"


def test_happy_path_enqueues_job_to_valkey(settings, minio_mock, redis_mock, db_factory_mock):
    """Anon job is RPUSH'd to anon_jobs with org_id, study_uid, and s3_key fields."""
    handler = make_store_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event()

    handler(event)

    redis_mock.rpush.assert_called_once()
    queue_name, payload_str = redis_mock.rpush.call_args[0]
    assert queue_name == "anon_jobs"
    payload = json.loads(payload_str)
    assert payload["org_id"] == ORG_ID
    assert payload["study_uid"] == STUDY_UID
    assert payload["s3_key"] == f"{ORG_ID}/{STUDY_UID}.dcm"


def test_happy_path_upserts_studies_row(settings, minio_mock, redis_mock, db_factory_mock):
    """DB upsert uses INSERT ... ON CONFLICT DO UPDATE for idempotency."""
    handler = make_store_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event()

    handler(event)

    db_factory_mock.assert_called_once()
    conn = db_factory_mock.return_value
    cursor = conn.cursor.return_value.__enter__.return_value
    execute_sql = cursor.execute.call_args[0][0]
    assert "ON CONFLICT" in execute_sql
    assert "DO UPDATE" in execute_sql
    params = cursor.execute.call_args[0][1]
    assert params[0] == ORG_ID
    assert params[1] == STUDY_UID
    assert params[2] == "received"


def test_duplicate_store_returns_success(settings, minio_mock, redis_mock, db_factory_mock):
    """A second C-STORE for the same StudyInstanceUID succeeds (upsert is idempotent)."""
    handler = make_store_handler(settings, minio_mock, redis_mock, db_factory_mock)

    result1 = handler(_make_event())
    result2 = handler(_make_event())

    assert result1 == STATUS_SUCCESS
    assert result2 == STATUS_SUCCESS
    assert minio_mock.put_object.call_count == 2
    assert redis_mock.rpush.call_count == 2


# ── Error paths ───────────────────────────────────────────────────────────────


def test_encode_failure_returns_cannot_understand(settings, minio_mock, redis_mock, db_factory_mock):
    """encoded_dataset() raising an exception returns 0xC000 without touching MinIO."""
    handler = make_store_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event(raise_on_encode=True)

    result = handler(event)

    assert result == STATUS_CANNOT_UNDERSTAND
    minio_mock.put_object.assert_not_called()
    redis_mock.rpush.assert_not_called()
    db_factory_mock.assert_not_called()


def test_minio_failure_returns_out_of_resources(settings, minio_mock, redis_mock, db_factory_mock):
    """MinIO write failure returns 0xA700 and does NOT enqueue a Valkey job."""
    minio_mock.put_object.side_effect = Exception("MinIO connection refused")
    handler = make_store_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event()

    result = handler(event)

    assert result == STATUS_OUT_OF_RESOURCES
    redis_mock.rpush.assert_not_called()
    db_factory_mock.assert_not_called()


def test_oversized_file_returns_out_of_resources(settings, minio_mock, redis_mock, db_factory_mock):
    """Files exceeding dicom_max_file_mb return 0xA700 before touching MinIO."""
    # settings.max_file_bytes = 10 MB; send 11 MB
    oversized = b"\x00" * (11 * 1024 * 1024)
    handler = make_store_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event(encoded_bytes=oversized)

    result = handler(event)

    assert result == STATUS_OUT_OF_RESOURCES
    minio_mock.put_object.assert_not_called()
    redis_mock.rpush.assert_not_called()
    db_factory_mock.assert_not_called()


def test_db_failure_does_not_prevent_success(settings, minio_mock, redis_mock, db_factory_mock):
    """DB upsert failure is logged but does not fail the C-STORE (file is safe in MinIO)."""
    db_factory_mock.side_effect = Exception("DB connection refused")
    handler = make_store_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event()

    result = handler(event)

    # File is in MinIO, job is enqueued — return success to the PACS sender
    assert result == STATUS_SUCCESS
    minio_mock.put_object.assert_called_once()
    redis_mock.rpush.assert_called_once()


def test_valkey_failure_does_not_prevent_success(settings, minio_mock, redis_mock, db_factory_mock):
    """Valkey enqueue failure is logged but does not fail the C-STORE."""
    redis_mock.rpush.side_effect = Exception("Valkey connection refused")
    handler = make_store_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event()

    result = handler(event)

    assert result == STATUS_SUCCESS
    minio_mock.put_object.assert_called_once()


# ── Edge cases ────────────────────────────────────────────────────────────────


def test_missing_study_uid_uses_fallback_uuid(settings, minio_mock, redis_mock, db_factory_mock):
    """Missing StudyInstanceUID generates a UUID fallback instead of crashing."""
    handler = make_store_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event(missing_study_uid=True)

    result = handler(event)

    assert result == STATUS_SUCCESS
    # The MinIO key should use the fallback UUID — verify it is NOT the real study UID
    key = minio_mock.put_object.call_args[0][1]
    assert key.startswith(f"{ORG_ID}/")
    assert key != f"{ORG_ID}/{STUDY_UID}.dcm"
    assert key.endswith(".dcm")
    # The fallback UID is a valid UUID (36-char form) + ".dcm"
    fallback_uid = key[len(f"{ORG_ID}/"):-4]  # strip prefix and ".dcm"
    uuid.UUID(fallback_uid)  # raises ValueError if not a valid UUID
    # Verify the Valkey payload also carries the fallback UID (not the original)
    redis_mock.rpush.assert_called_once()
    _, payload_str = redis_mock.rpush.call_args[0]
    payload = json.loads(payload_str)
    assert payload["study_uid"] == fallback_uid
    assert payload["s3_key"] == key


def test_exact_size_limit_is_accepted(settings, minio_mock, redis_mock, db_factory_mock):
    """A file exactly at the size limit is accepted."""
    exact = b"\x00" * settings.max_file_bytes
    handler = make_store_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event(encoded_bytes=exact)

    result = handler(event)

    assert result == STATUS_SUCCESS
    minio_mock.put_object.assert_called_once()


def test_one_byte_over_limit_is_rejected(settings, minio_mock, redis_mock, db_factory_mock):
    """A file one byte over the size limit is rejected."""
    over = b"\x00" * (settings.max_file_bytes + 1)
    handler = make_store_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event(encoded_bytes=over)

    result = handler(event)

    assert result == STATUS_OUT_OF_RESOURCES


# ── UID validation ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("bad_uid", [
    "../anonymised/malicious",      # path traversal attempt
    "uid with spaces",              # spaces not in DICOM charset
    "uid\x00null",                  # null byte — psycopg2 TEXT rejects this
    "uid\u2603snowman",             # unicode outside ASCII
    "a" * 65,                       # too long (>64 chars)
    "",                             # empty string
])
def test_invalid_study_uid_returns_cannot_understand(
    bad_uid, settings, minio_mock, redis_mock, db_factory_mock
):
    """StudyInstanceUIDs containing invalid characters are rejected before MinIO/DB."""
    handler = make_store_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event(study_uid=bad_uid)

    result = handler(event)

    assert result == STATUS_CANNOT_UNDERSTAND
    minio_mock.put_object.assert_not_called()
    redis_mock.rpush.assert_not_called()
    db_factory_mock.assert_not_called()
