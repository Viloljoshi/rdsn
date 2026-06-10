"""Tests for the DICOM SCP C-STORE handler and association lifecycle handlers.

All external dependencies (MinIO, Redis, psycopg2) are mocked — these tests
verify handler logic in isolation. The integration test (SCP + real MinIO +
real Valkey + storescu) is deferred to the demo smoke test (Unit 12a).
"""

import json
import threading
import uuid
from collections import defaultdict
from unittest.mock import MagicMock

import pytest

from dicom_scp.config import DicomScpSettings
from dicom_scp.handler import (
    STATUS_CANNOT_UNDERSTAND,
    STATUS_OUT_OF_RESOURCES,
    STATUS_SUCCESS,
    _enqueue_studies,
    _is_ai_result_sop,
    make_aborted_handler,
    make_released_handler,
    make_store_handler,
)

STUDY_UID = "1.2.840.10008.5.1.4.1.1.2.1.20240101120000"
SOP_UID = "1.2.840.10008.5.1.4.1.1.2.1.20240101120001"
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
    """Return a db_factory mock whose cursor returns (1,) for fetchone (first file)
    and rowcount=1 for UPDATE queries by default."""
    conn = MagicMock()
    conn.__enter__ = MagicMock(return_value=conn)
    conn.__exit__ = MagicMock(return_value=False)
    cursor = MagicMock()
    cursor.__enter__ = MagicMock(return_value=cursor)
    cursor.__exit__ = MagicMock(return_value=False)
    cursor.rowcount = 1
    # fetchone returns (1,) → files_received=1 → is_first_file=True
    cursor.fetchone.return_value = (1,)
    conn.cursor.return_value = cursor
    factory = MagicMock(return_value=conn)
    return factory


@pytest.fixture
def assoc_registry():
    return defaultdict(set)


@pytest.fixture
def registry_lock():
    return threading.Lock()


def _make_assoc(ae_title=b"PACS_SCP        ", address="192.168.1.100", port=11112):
    """Build a mock pynetdicom association with requestor info."""
    assoc = MagicMock()
    assoc.requestor.ae_title = ae_title
    assoc.requestor.address = address
    assoc.requestor.port = port
    return assoc


def _make_event(
    study_uid=STUDY_UID,
    sop_uid=SOP_UID,
    encoded_bytes=SAMPLE_BYTES,
    raise_on_encode=False,
    missing_study_uid=False,
    missing_sop_uid=False,
    assoc=None,
):
    event = MagicMock()
    if assoc is not None:
        event.assoc = assoc
    else:
        # Default: assoc with a sensible requestor so source PACS extraction works
        event.assoc = _make_assoc()
    if raise_on_encode:
        event.encoded_dataset.side_effect = RuntimeError("simulated encode failure")
    else:
        event.encoded_dataset.return_value = encoded_bytes
    if missing_study_uid:
        del event.dataset.StudyInstanceUID
        type(event.dataset).StudyInstanceUID = property(
            lambda self: (_ for _ in ()).throw(AttributeError("StudyInstanceUID missing"))
        )
    else:
        event.dataset.StudyInstanceUID = study_uid
    if missing_sop_uid:
        del event.dataset.SOPInstanceUID
        type(event.dataset).SOPInstanceUID = property(
            lambda self: (_ for _ in ()).throw(AttributeError("SOPInstanceUID missing"))
        )
    else:
        event.dataset.SOPInstanceUID = sop_uid
    return event


def _make_handler(settings, minio_mock, redis_mock, db_factory_mock, assoc_registry=None, registry_lock=None):
    if assoc_registry is None:
        assoc_registry = defaultdict(set)
    if registry_lock is None:
        registry_lock = threading.Lock()
    return make_store_handler(
        settings, minio_mock, redis_mock, db_factory_mock,
        assoc_registry, registry_lock,
    )


# ── Happy path — C-STORE handler ─────────────────────────────────────────────


def test_happy_path_returns_success(settings, minio_mock, redis_mock, db_factory_mock):
    """Successful C-STORE returns 0x0000 and writes to MinIO + DB."""
    handler = _make_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event()

    result = handler(event)

    assert result == STATUS_SUCCESS
    # publish_study_status now uses HTTP POST (not Redis publish) — no redis.publish assertion


def test_happy_path_writes_correct_minio_key(settings, minio_mock, redis_mock, db_factory_mock):
    """MinIO key follows originals/{org_id}/{study_uid}/{sop_uid}.dcm convention."""
    handler = _make_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event()

    handler(event)

    minio_mock.put_object.assert_called_once()
    bucket = minio_mock.put_object.call_args[0][0]
    key = minio_mock.put_object.call_args[0][1]
    assert bucket == "originals"
    assert key == f"{ORG_ID}/{STUDY_UID}/{SOP_UID}.dcm"


def test_second_cstore_uses_different_sop_key(settings, minio_mock, redis_mock, db_factory_mock):
    """Second C-STORE for same study but different SOP UID writes to a distinct key."""
    sop2 = "1.2.840.10008.5.1.4.1.1.2.1.20240101120002"
    handler = _make_handler(settings, minio_mock, redis_mock, db_factory_mock)

    handler(_make_event(sop_uid=SOP_UID))
    handler(_make_event(sop_uid=sop2))

    assert minio_mock.put_object.call_count == 2
    keys = [c[0][1] for c in minio_mock.put_object.call_args_list]
    assert f"{ORG_ID}/{STUDY_UID}/{SOP_UID}.dcm" in keys
    assert f"{ORG_ID}/{STUDY_UID}/{sop2}.dcm" in keys


def test_cstore_does_not_enqueue_directly(settings, minio_mock, redis_mock, db_factory_mock):
    """C-STORE handler NEVER enqueues a job — enqueueing is deferred to EVT_RELEASED."""
    handler = _make_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event()

    handler(event)

    redis_mock.rpush.assert_not_called()


def test_happy_path_upserts_studies_row_with_receiving_status(
    settings, minio_mock, redis_mock, db_factory_mock
):
    """DB upsert sets status='receiving' and uses atomic files_received increment."""
    handler = _make_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event()

    handler(event)

    db_factory_mock.assert_called_once()
    conn = db_factory_mock.return_value
    cursor = conn.cursor.return_value.__enter__.return_value
    sql = cursor.execute.call_args[0][0]
    assert "ON CONFLICT" in sql
    assert "files_received" in sql
    assert "last_file_received_at" in sql
    params = cursor.execute.call_args[0][1]
    assert params[0] == ORG_ID
    assert params[1] == STUDY_UID
    assert params[2] == "receiving"


def test_source_pacs_columns_included_in_insert(settings, minio_mock, redis_mock, db_factory_mock):
    """INSERT includes source_ae_title, source_host, source_port from the association requestor."""
    assoc = _make_assoc(ae_title=b"STORESCU        ", address="10.0.0.5", port=56789)
    handler = _make_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event(assoc=assoc)

    handler(event)

    cursor = db_factory_mock.return_value.cursor.return_value.__enter__.return_value
    sql = cursor.execute.call_args[0][0]
    params = cursor.execute.call_args[0][1]

    assert "source_ae_title" in sql
    assert "source_host" in sql
    assert "source_port" in sql
    # source columns must NOT appear in the DO UPDATE SET clause
    update_clause = sql.split("DO UPDATE SET", 1)[1]
    assert "source_ae_title" not in update_clause
    assert "source_host" not in update_clause
    assert "source_port" not in update_clause
    # params: (org_id, study_uid, status, source_ae_title, source_host, source_port)
    assert params[3] == "STORESCU"   # bytes decoded and stripped
    assert params[4] == "10.0.0.5"
    assert params[5] == 56789


def test_source_pacs_ae_title_decoded_and_stripped(settings, minio_mock, redis_mock, db_factory_mock):
    """AE title bytes are decoded from ASCII and whitespace is stripped."""
    assoc = _make_assoc(ae_title=b"PACSNODE        ")  # 16-byte padded AE title
    handler = _make_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event(assoc=assoc)

    handler(event)

    cursor = db_factory_mock.return_value.cursor.return_value.__enter__.return_value
    params = cursor.execute.call_args[0][1]
    assert params[3] == "PACSNODE"


def test_source_pacs_columns_none_when_requestor_unavailable(
    settings, minio_mock, redis_mock, db_factory_mock
):
    """When requestor attributes raise, source columns fall back to None (NULL in DB)."""
    assoc = MagicMock()
    assoc.requestor.ae_title  # access is fine ...
    # ... but the whole requestor block raises
    type(assoc).requestor = property(lambda self: (_ for _ in ()).throw(RuntimeError("no requestor")))

    handler = _make_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event(assoc=assoc)

    result = handler(event)

    assert result == STATUS_SUCCESS
    cursor = db_factory_mock.return_value.cursor.return_value.__enter__.return_value
    params = cursor.execute.call_args[0][1]
    assert params[3] is None  # source_ae_title
    assert params[4] is None  # source_host
    assert params[5] is None  # source_port


def test_second_cstore_increments_files_received(settings, minio_mock, redis_mock, db_factory_mock):
    """Second C-STORE for same study calls the upsert a second time (atomic increment)."""
    handler = _make_handler(settings, minio_mock, redis_mock, db_factory_mock)

    handler(_make_event(sop_uid=SOP_UID))
    handler(_make_event(sop_uid="1.2.3.4.5.6"))

    assert db_factory_mock.call_count == 2


def test_cstore_registers_study_in_assoc_registry(
    settings, minio_mock, redis_mock, db_factory_mock
):
    """After a successful C-STORE, the study_uid is registered in assoc_registry."""
    registry = defaultdict(set)
    lock = threading.Lock()
    fake_assoc = object()
    event = _make_event(assoc=fake_assoc)
    handler = make_store_handler(
        settings, minio_mock, redis_mock, db_factory_mock, registry, lock
    )

    handler(event)

    assoc_id = id(fake_assoc)
    assert assoc_id in registry
    assert STUDY_UID in registry[assoc_id]


# ── Error paths — C-STORE handler ────────────────────────────────────────────


def test_encode_failure_returns_cannot_understand(settings, minio_mock, redis_mock, db_factory_mock):
    """encoded_dataset() raising an exception returns 0xC000 without touching MinIO."""
    handler = _make_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event(raise_on_encode=True)

    result = handler(event)

    assert result == STATUS_CANNOT_UNDERSTAND
    minio_mock.put_object.assert_not_called()
    redis_mock.rpush.assert_not_called()
    db_factory_mock.assert_not_called()


def test_minio_failure_returns_out_of_resources(settings, minio_mock, redis_mock, db_factory_mock):
    """MinIO write failure returns 0xA700 and does NOT upsert DB or enqueue a job."""
    minio_mock.put_object.side_effect = Exception("MinIO connection refused")
    handler = _make_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event()

    result = handler(event)

    assert result == STATUS_OUT_OF_RESOURCES
    redis_mock.rpush.assert_not_called()
    db_factory_mock.assert_not_called()


def test_minio_failure_does_not_register_in_assoc_registry(
    settings, minio_mock, redis_mock, db_factory_mock
):
    """MinIO failure prevents registry entry — EVT_RELEASED has nothing to queue."""
    minio_mock.put_object.side_effect = Exception("MinIO connection refused")
    registry = defaultdict(set)
    lock = threading.Lock()
    fake_assoc = object()
    event = _make_event(assoc=fake_assoc)
    handler = make_store_handler(
        settings, minio_mock, redis_mock, db_factory_mock, registry, lock
    )

    handler(event)

    assert id(fake_assoc) not in registry


def test_oversized_file_returns_out_of_resources(settings, minio_mock, redis_mock, db_factory_mock):
    """Files exceeding dicom_max_file_mb return 0xA700 before touching MinIO."""
    oversized = b"\x00" * (11 * 1024 * 1024)
    handler = _make_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event(encoded_bytes=oversized)

    result = handler(event)

    assert result == STATUS_OUT_OF_RESOURCES
    minio_mock.put_object.assert_not_called()
    redis_mock.rpush.assert_not_called()
    db_factory_mock.assert_not_called()


def test_db_failure_returns_success_but_no_registry_entry(
    settings, minio_mock, redis_mock, db_factory_mock
):
    """DB upsert failure is logged; handler returns success (file safe in MinIO)
    but study is NOT registered in the association registry."""
    db_factory_mock.side_effect = Exception("DB connection refused")
    registry = defaultdict(set)
    lock = threading.Lock()
    fake_assoc = object()
    event = _make_event(assoc=fake_assoc)
    handler = make_store_handler(
        settings, minio_mock, redis_mock, db_factory_mock, registry, lock
    )

    result = handler(event)

    assert result == STATUS_SUCCESS
    minio_mock.put_object.assert_called_once()
    # Study must NOT be in registry — no row in DB means EVT_RELEASED would fail
    assert id(fake_assoc) not in registry


# ── Edge cases — C-STORE handler ─────────────────────────────────────────────


def test_missing_study_uid_uses_fallback_uuid(settings, minio_mock, redis_mock, db_factory_mock):
    """Missing StudyInstanceUID generates a UUID fallback instead of crashing."""
    handler = _make_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event(missing_study_uid=True)

    result = handler(event)

    assert result == STATUS_SUCCESS
    key = minio_mock.put_object.call_args[0][1]
    assert key.startswith(f"{ORG_ID}/")
    assert key.endswith(".dcm")
    # Key structure: {org_id}/{study_uid}/{sop_uid}.dcm — 3 path components after split
    parts = key.split("/")
    assert len(parts) == 3
    fallback_study = parts[1]
    uuid.UUID(fallback_study)  # raises ValueError if not a valid UUID


def test_missing_sop_uid_uses_fallback_uuid(settings, minio_mock, redis_mock, db_factory_mock):
    """Missing SOPInstanceUID generates a UUID fallback; the file is still stored."""
    handler = _make_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event(missing_sop_uid=True)

    result = handler(event)

    assert result == STATUS_SUCCESS
    key = minio_mock.put_object.call_args[0][1]
    parts = key.split("/")
    assert len(parts) == 3  # org/study/sop.dcm
    sop_part = parts[2][:-4]  # strip ".dcm"
    uuid.UUID(sop_part)  # raises ValueError if not a valid UUID


def test_exact_size_limit_is_accepted(settings, minio_mock, redis_mock, db_factory_mock):
    """A file exactly at the size limit is accepted."""
    exact = b"\x00" * settings.max_file_bytes
    handler = _make_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event(encoded_bytes=exact)

    result = handler(event)

    assert result == STATUS_SUCCESS
    minio_mock.put_object.assert_called_once()


def test_one_byte_over_limit_is_rejected(settings, minio_mock, redis_mock, db_factory_mock):
    """A file one byte over the size limit is rejected."""
    over = b"\x00" * (settings.max_file_bytes + 1)
    handler = _make_handler(settings, minio_mock, redis_mock, db_factory_mock)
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
    handler = _make_handler(settings, minio_mock, redis_mock, db_factory_mock)
    event = _make_event(study_uid=bad_uid)

    result = handler(event)

    assert result == STATUS_CANNOT_UNDERSTAND
    minio_mock.put_object.assert_not_called()
    redis_mock.rpush.assert_not_called()
    db_factory_mock.assert_not_called()


# ── EVT_RELEASED handler ──────────────────────────────────────────────────────


def test_released_enqueues_studies_for_association(
    settings, redis_mock, db_factory_mock
):
    """EVT_RELEASED calls _enqueue_studies for each study registered in the assoc."""
    registry = defaultdict(set)
    lock = threading.Lock()
    fake_assoc = object()
    assoc_id = id(fake_assoc)
    registry[assoc_id] = {STUDY_UID}

    # Cursor rowcount=1 → UPDATE transitions to 'received'
    conn = db_factory_mock.return_value
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.rowcount = 1

    handler = make_released_handler(settings, registry, lock, redis_mock, db_factory_mock)
    event = MagicMock()
    event.assoc = fake_assoc

    handler(event)

    redis_mock.rpush.assert_called_once()
    queue_name, payload_str = redis_mock.rpush.call_args[0]
    assert queue_name == "anon_jobs"
    payload = json.loads(payload_str)
    assert payload["org_id"] == ORG_ID
    assert payload["study_uid"] == STUDY_UID
    # publish_study_status now uses HTTP POST (not Redis publish) — no redis.publish assertion


def test_released_pops_assoc_from_registry(settings, redis_mock, db_factory_mock):
    """EVT_RELEASED removes the association entry from the registry."""
    registry = defaultdict(set)
    lock = threading.Lock()
    fake_assoc = object()
    assoc_id = id(fake_assoc)
    registry[assoc_id] = {STUDY_UID}

    handler = make_released_handler(settings, registry, lock, redis_mock, db_factory_mock)
    event = MagicMock()
    event.assoc = fake_assoc

    handler(event)

    assert assoc_id not in registry


def test_released_with_no_files_does_nothing(settings, redis_mock, db_factory_mock):
    """EVT_RELEASED with empty registry entry (0 files) — no DB call, no enqueue."""
    registry = defaultdict(set)
    lock = threading.Lock()
    fake_assoc = object()
    # Don't add any studies to the registry for this assoc

    handler = make_released_handler(settings, registry, lock, redis_mock, db_factory_mock)
    event = MagicMock()
    event.assoc = fake_assoc

    handler(event)

    db_factory_mock.assert_not_called()
    redis_mock.rpush.assert_not_called()


def test_released_twice_second_is_noop(settings, redis_mock, db_factory_mock):
    """Double EVT_RELEASED (or EVT_RELEASED after EVT_RELEASED): second enqueue is a no-op.

    Simulated by calling _enqueue_studies directly with rowcount=0 on the second call,
    which mirrors the at-most-once conditional UPDATE guard.
    """
    # First call: rowcount=1 → enqueues
    conn = db_factory_mock.return_value
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.rowcount = 1

    org_id = settings.org_id
    _enqueue_studies({STUDY_UID}, redis_mock, db_factory_mock, org_id)

    assert redis_mock.rpush.call_count == 1

    # Second call: same study, rowcount=0 (already transitioned) → no-op
    cursor.rowcount = 0
    _enqueue_studies({STUDY_UID}, redis_mock, db_factory_mock, org_id)

    # Still only 1 enqueue total
    assert redis_mock.rpush.call_count == 1


# ── EVT_ABORTED handler ───────────────────────────────────────────────────────


def test_aborted_with_files_enqueues_study(settings, redis_mock, db_factory_mock):
    """EVT_ABORTED with files_received >= threshold enqueues the study."""
    registry = defaultdict(set)
    lock = threading.Lock()
    fake_assoc = object()
    assoc_id = id(fake_assoc)
    registry[assoc_id] = {STUDY_UID}

    # First DB call (files_received query): return 1 file
    # Second DB call (_enqueue_studies UPDATE): rowcount=1
    conn = db_factory_mock.return_value
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = (1,)  # files_received = 1
    cursor.rowcount = 1

    handler = make_aborted_handler(settings, registry, lock, redis_mock, db_factory_mock)
    event = MagicMock()
    event.assoc = fake_assoc

    handler(event)

    redis_mock.rpush.assert_called_once()
    _, payload_str = redis_mock.rpush.call_args[0]
    payload = json.loads(payload_str)
    assert payload["study_uid"] == STUDY_UID


def test_aborted_with_zero_files_does_not_enqueue(settings, redis_mock, db_factory_mock):
    """EVT_ABORTED with files_received=0 (below threshold) skips the study."""
    registry = defaultdict(set)
    lock = threading.Lock()
    fake_assoc = object()
    assoc_id = id(fake_assoc)
    registry[assoc_id] = {STUDY_UID}

    conn = db_factory_mock.return_value
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = (0,)  # files_received = 0

    handler = make_aborted_handler(settings, registry, lock, redis_mock, db_factory_mock)
    event = MagicMock()
    event.assoc = fake_assoc

    handler(event)

    redis_mock.rpush.assert_not_called()


def test_aborted_with_no_registry_entry_does_nothing(settings, redis_mock, db_factory_mock):
    """EVT_ABORTED with no assoc in registry — no DB call, no enqueue."""
    registry = defaultdict(set)
    lock = threading.Lock()
    fake_assoc = object()

    handler = make_aborted_handler(settings, registry, lock, redis_mock, db_factory_mock)
    event = MagicMock()
    event.assoc = fake_assoc

    handler(event)

    db_factory_mock.assert_not_called()
    redis_mock.rpush.assert_not_called()


# ── Timer / at-most-once enqueue guard ───────────────────────────────────────


def test_enqueue_studies_noop_if_not_receiving(settings, redis_mock, db_factory_mock):
    """_enqueue_studies is a no-op when the study is already past 'receiving' (rowcount=0)."""
    conn = db_factory_mock.return_value
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.rowcount = 0  # UPDATE matched nothing — study already advanced

    _enqueue_studies({STUDY_UID}, redis_mock, db_factory_mock, ORG_ID)

    redis_mock.rpush.assert_not_called()


def test_enqueue_studies_queues_when_receiving(settings, redis_mock, db_factory_mock):
    """_enqueue_studies enqueues when the conditional UPDATE succeeds (rowcount=1)."""
    conn = db_factory_mock.return_value
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.rowcount = 1

    _enqueue_studies({STUDY_UID}, redis_mock, db_factory_mock, ORG_ID)

    redis_mock.rpush.assert_called_once()
    queue_name, payload_str = redis_mock.rpush.call_args[0]
    assert queue_name == "anon_jobs"
    payload = json.loads(payload_str)
    assert payload["org_id"] == ORG_ID
    assert payload["study_uid"] == STUDY_UID
    # publish_study_status now uses HTTP POST (not Redis publish) — no redis.publish assertion


# ── AI result SOP detection (_is_ai_result_sop) ───────────────────────────────

SR_UID = "1.2.840.10008.5.1.4.1.1.88.67"          # Comprehensive SR
GSPS_UID = "1.2.840.10008.5.1.4.1.1.11.1"          # Grayscale Softcopy PS
SEG_UID = "1.2.840.10008.5.1.4.1.1.66.4"            # Segmentation Storage
CT_UID = "1.2.840.10008.5.1.4.1.1.2"               # CT Image Storage (normal patient SOP)
ALIAS_ID = str(uuid.uuid4())


def test_is_ai_result_sop_sr_prefix():
    """SR prefix UID is detected as an AI result SOP."""
    assert _is_ai_result_sop(SR_UID) is True


def test_is_ai_result_sop_gsps_exact():
    """GSPS exact UID is detected as an AI result SOP."""
    assert _is_ai_result_sop(GSPS_UID) is True


def test_is_ai_result_sop_seg_exact():
    """SEG exact UID is detected as an AI result SOP."""
    assert _is_ai_result_sop(SEG_UID) is True


def test_is_ai_result_sop_ct_false():
    """CT SOP class UID is NOT an AI result SOP."""
    assert _is_ai_result_sop(CT_UID) is False


def test_is_ai_result_sop_empty_false():
    """Empty SOP class UID is NOT an AI result SOP."""
    assert _is_ai_result_sop("") is False


# ── _handle_result_store via make_store_handler ───────────────────────────────


def _make_result_db_factory(alias_id=ALIAS_ID, org_id=ORG_ID, study_id=42,
                             known_vendor=False, study_found=True, edge_id=None):
    """Build a db_factory mock for result ingest path.

    First call (study lookup): returns
        (study_id, alias_id, org_id, ae, host, port, edge_id) or None.
    Second call (vendor check): returns (1,) if known_vendor else None.
    Third call (status update): succeeds silently (rowcount=1).
    """
    # Connection 1 — study lookup
    conn1 = MagicMock()
    conn1.__enter__ = MagicMock(return_value=conn1)
    conn1.__exit__ = MagicMock(return_value=False)
    cur1 = MagicMock()
    cur1.__enter__ = MagicMock(return_value=cur1)
    cur1.__exit__ = MagicMock(return_value=False)
    if study_found:
        cur1.fetchone.return_value = (study_id, alias_id, org_id, "PACS", "10.0.0.1", 11112, edge_id)
    else:
        cur1.fetchone.return_value = None
    conn1.cursor.return_value = cur1

    # Connection 2 — vendor check
    conn2 = MagicMock()
    conn2.__enter__ = MagicMock(return_value=conn2)
    conn2.__exit__ = MagicMock(return_value=False)
    cur2 = MagicMock()
    cur2.__enter__ = MagicMock(return_value=cur2)
    cur2.__exit__ = MagicMock(return_value=False)
    cur2.fetchone.return_value = (1,) if known_vendor else None
    conn2.cursor.return_value = cur2

    # Connection 3 — status update
    conn3 = MagicMock()
    conn3.__enter__ = MagicMock(return_value=conn3)
    conn3.__exit__ = MagicMock(return_value=False)
    cur3 = MagicMock()
    cur3.__enter__ = MagicMock(return_value=cur3)
    cur3.__exit__ = MagicMock(return_value=False)
    cur3.rowcount = 1
    conn3.cursor.return_value = cur3

    factory = MagicMock(side_effect=[conn1, conn2, conn3])
    factory._status_cursor = cur3  # exposed so tests can inspect the status UPDATE
    return factory


def _make_result_event(study_uid=STUDY_UID, sop_uid=SR_UID, sop_class_uid=SR_UID,
                        encoded_bytes=SAMPLE_BYTES, ae_title=b"VENDOR_AI       "):
    """Build a mock event with SOPClassUID set to an SR/result UID."""
    event = MagicMock()
    event.assoc = _make_assoc(ae_title=ae_title)
    event.encoded_dataset.return_value = encoded_bytes
    event.dataset.StudyInstanceUID = study_uid
    event.dataset.SOPInstanceUID = sop_uid
    event.dataset.SOPClassUID = sop_class_uid
    return event


def test_result_store_minio_key_pattern(settings, minio_mock, redis_mock):
    """SR SOP class: MinIO put_object called with anonymised/{org}/{alias}/results/{sop}.dcm."""
    db_factory = _make_result_db_factory()
    handler = _make_handler(settings, minio_mock, redis_mock, db_factory)
    event = _make_result_event()

    result = handler(event)

    assert result == STATUS_SUCCESS
    minio_mock.put_object.assert_called_once()
    bucket = minio_mock.put_object.call_args[0][0]
    key = minio_mock.put_object.call_args[0][1]
    assert bucket == "anonymised"
    assert key == f"{ORG_ID}/{ALIAS_ID}/results/{SR_UID}.dcm"


def test_result_store_redis_lpush_called(settings, minio_mock, redis_mock):
    """SR SOP class: redis lpush called with RESULT_INGEST_JOBS queue name."""
    from shared.queue_names import RESULT_INGEST_JOBS

    db_factory = _make_result_db_factory()
    handler = _make_handler(settings, minio_mock, redis_mock, db_factory)
    event = _make_result_event()

    result = handler(event)

    assert result == STATUS_SUCCESS
    redis_mock.lpush.assert_called_once()
    queue_name, payload_str = redis_mock.lpush.call_args[0]
    assert queue_name == RESULT_INGEST_JOBS
    payload = json.loads(payload_str)
    assert payload["alias_id"] == ALIAS_ID
    assert payload["org_id"] == ORG_ID
    assert payload["sop_class_uid"] == SR_UID
    assert "minio_key" in payload


def test_edge_origin_result_held_for_poll_no_enqueue(settings, minio_mock, redis_mock):
    """An edge-origin study (edge_id set) must NOT enqueue RESULT_INGEST_JOBS.

    Central has no PHI vault entry for it — re-identification would 404. The result
    is stored and held at ai_result_available for the edge to poll.
    """
    db_factory = _make_result_db_factory(edge_id="edge-xyz")
    handler = _make_handler(settings, minio_mock, redis_mock, db_factory)
    event = _make_result_event()

    result = handler(event)

    assert result == STATUS_SUCCESS
    minio_mock.put_object.assert_called_once()  # result still stored
    redis_mock.lpush.assert_not_called()        # but NOT sent for central re-id
    # status update set ai_result_available (not ai_result_received)
    status_calls = " ".join(str(c) for c in db_factory._status_cursor.execute.call_args_list)
    assert "ai_result_available" in status_calls


def test_result_store_study_not_found_returns_success_no_minio(settings, minio_mock, redis_mock):
    """When study not found by study_instance_uid: STATUS_SUCCESS, no MinIO call."""
    db_factory = _make_result_db_factory(study_found=False)
    handler = _make_handler(settings, minio_mock, redis_mock, db_factory)
    event = _make_result_event()

    result = handler(event)

    assert result == STATUS_SUCCESS
    minio_mock.put_object.assert_not_called()
    redis_mock.lpush.assert_not_called()


def test_normal_sop_uses_anon_jobs_path(settings, minio_mock, redis_mock, db_factory_mock):
    """CT SOP class goes through normal path: MinIO originals/ write, no lpush."""
    handler = _make_handler(settings, minio_mock, redis_mock, db_factory_mock)
    # CT SOP class UID — normal patient image
    event = _make_event()
    event.dataset.SOPClassUID = CT_UID

    result = handler(event)

    assert result == STATUS_SUCCESS
    # Normal path writes to "originals" bucket
    bucket = minio_mock.put_object.call_args[0][0]
    assert bucket == "originals"
    # Normal path does NOT use lpush (result path uses lpush; normal uses rpush via EVT_RELEASED)
    redis_mock.lpush.assert_not_called()
