"""Tests for the DICOM SCP deliver SCU worker.

All external dependencies (MinIO, Redis, psycopg2) and the shared egress
functions are mocked — these tests verify the deliver worker logic in isolation.

The deliver worker downloads anonymised files into memory and dispatches to the
shared egress implementation by protocol:
    cstore   → shared.egress.send_cstore (imported as dicom_scp.deliver.send_cstore)
    dicomweb → shared.egress.send_dicomweb (imported as dicom_scp.deliver.send_dicomweb)

Scenarios covered:
- Happy path (C-STORE): files delivered → status advances to 'delivered'
- Happy path (DICOMweb STOW-RS): files POSTed → status advances to 'delivered'
- Error path: egress raises → status NOT advanced, job LREMed
- Edge case: 0 files in MinIO → no egress call, status NOT advanced
- Edge case: dicomweb job without destination_url → failure, status NOT advanced
"""

import json
import threading
import uuid
from unittest.mock import MagicMock, patch

import pytest

from dicom_scp.config import DicomScpSettings
from dicom_scp.deliver import _process_deliver_job, run_deliver_worker

ORG_ID = "demo-org"
ALIAS_ID = str(uuid.uuid4())
DEST_AE = "REMOTE_PACS"
DEST_HOST = "pacs.example.com"
DEST_PORT = 11112
DEST_URL = "https://pacs.example.com/dicomweb"


# ── Fixtures ───────────────────────────────────────────────────────────────────


@pytest.fixture
def settings(monkeypatch):
    monkeypatch.setenv("MINIO_ACCESS_KEY", "minioadmin")
    monkeypatch.setenv("MINIO_SECRET_KEY", "miniopassword")
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost/test")
    monkeypatch.setenv("REDIS_URL", "redis://:testpassword@localhost:6379/0")
    return DicomScpSettings(org_id=ORG_ID)


@pytest.fixture
def cstore_job():
    return json.dumps({
        "org_id": ORG_ID,
        "alias_id": ALIAS_ID,
        "protocol": "cstore",
        "destination_ae": DEST_AE,
        "destination_host": DEST_HOST,
        "destination_port": DEST_PORT,
        "actor": "test-user@example.com",
    }).encode()


@pytest.fixture
def dicomweb_job():
    return json.dumps({
        "org_id": ORG_ID,
        "alias_id": ALIAS_ID,
        "protocol": "dicomweb",
        "destination_url": DEST_URL,
        "actor": "test-user@example.com",
    }).encode()


@pytest.fixture
def legacy_job():
    """A pre-feature job with no 'protocol' key — must default to cstore."""
    return json.dumps({
        "org_id": ORG_ID,
        "alias_id": ALIAS_ID,
        "destination_ae": DEST_AE,
        "destination_host": DEST_HOST,
        "destination_port": DEST_PORT,
        "actor": "test-user@example.com",
    }).encode()


def _make_minio_objects(n: int, org_id: str, alias_id: str) -> list:
    objs = []
    for i in range(n):
        obj = MagicMock()
        obj.object_name = f"{org_id}/{alias_id}/file_{i}.dcm"
        objs.append(obj)
    return objs


def _make_minio_mock(objects: list, dicom_bytes: bytes = b"DICOM") -> MagicMock:
    minio = MagicMock()
    minio.list_objects.return_value = objects

    def _get_object(bucket, key):
        response = MagicMock()
        response.read.return_value = dicom_bytes
        return response

    minio.get_object.side_effect = _get_object
    return minio


def _make_db_factory():
    conn = MagicMock()
    cursor = MagicMock()
    cursor.__enter__ = lambda s: cursor
    cursor.__exit__ = MagicMock(return_value=False)
    cursor.rowcount = 1
    conn.cursor.return_value = cursor
    conn.__enter__ = lambda s: conn
    conn.__exit__ = MagicMock(return_value=False)

    def db_factory():
        return conn

    db_factory._conn = conn
    db_factory._cursor = cursor
    return db_factory


def _make_redis_mock():
    r = MagicMock()
    r.lrem.return_value = 1
    return r


def _delivered(db_factory) -> bool:
    return any("delivered" in str(c) for c in db_factory._cursor.execute.call_args_list)


# ── C-STORE happy path ──────────────────────────────────────────────────────────


class TestCStoreHappyPath:
    def test_sends_via_cstore_and_advances_status(self, settings, cstore_job):
        objects = _make_minio_objects(3, ORG_ID, ALIAS_ID)
        minio = _make_minio_mock(objects)
        redis = _make_redis_mock()
        db_factory = _make_db_factory()

        with patch("dicom_scp.deliver.send_cstore") as mock_cstore, \
             patch("dicom_scp.deliver.send_dicomweb") as mock_stow:
            _process_deliver_job(cstore_job, settings, minio, redis, db_factory)

        mock_stow.assert_not_called()
        mock_cstore.assert_called_once()
        args, kwargs = mock_cstore.call_args
        assert args[0] == [b"DICOM", b"DICOM", b"DICOM"]  # all files loaded
        assert args[1] == DEST_AE
        assert args[2] == DEST_HOST
        assert args[3] == DEST_PORT
        assert kwargs.get("calling_ae_title") == settings.dicom_ae_title
        assert _delivered(db_factory)
        redis.lrem.assert_called_once()

    def test_legacy_job_defaults_to_cstore(self, settings, legacy_job):
        objects = _make_minio_objects(1, ORG_ID, ALIAS_ID)
        minio = _make_minio_mock(objects)
        redis = _make_redis_mock()
        db_factory = _make_db_factory()

        with patch("dicom_scp.deliver.send_cstore") as mock_cstore, \
             patch("dicom_scp.deliver.send_dicomweb") as mock_stow:
            _process_deliver_job(legacy_job, settings, minio, redis, db_factory)

        mock_stow.assert_not_called()
        mock_cstore.assert_called_once()
        assert _delivered(db_factory)


# ── DICOMweb STOW-RS happy path ──────────────────────────────────────────────────


class TestDicomwebHappyPath:
    def test_sends_via_stow_and_advances_status(self, settings, dicomweb_job):
        objects = _make_minio_objects(2, ORG_ID, ALIAS_ID)
        minio = _make_minio_mock(objects)
        redis = _make_redis_mock()
        db_factory = _make_db_factory()

        with patch("dicom_scp.deliver.send_cstore") as mock_cstore, \
             patch("dicom_scp.deliver.send_dicomweb") as mock_stow:
            _process_deliver_job(dicomweb_job, settings, minio, redis, db_factory)

        mock_cstore.assert_not_called()
        mock_stow.assert_called_once()
        args, _ = mock_stow.call_args
        assert args[0] == [b"DICOM", b"DICOM"]
        assert args[1] == DEST_URL
        assert args[2] is None  # no credentials for hospital STOW (per plan)
        assert _delivered(db_factory)
        redis.lrem.assert_called_once()

    def test_dicomweb_without_url_does_not_advance(self, settings):
        job = json.dumps({
            "org_id": ORG_ID,
            "alias_id": ALIAS_ID,
            "protocol": "dicomweb",
            "destination_url": "",
            "actor": "test",
        }).encode()
        objects = _make_minio_objects(1, ORG_ID, ALIAS_ID)
        minio = _make_minio_mock(objects)
        redis = _make_redis_mock()
        db_factory = _make_db_factory()

        with patch("dicom_scp.deliver.send_dicomweb") as mock_stow:
            _process_deliver_job(job, settings, minio, redis, db_factory)

        mock_stow.assert_not_called()
        assert not _delivered(db_factory)
        redis.lrem.assert_called_once()


# ── Failure handling ─────────────────────────────────────────────────────────────


class TestEgressFailure:
    def test_cstore_raise_does_not_advance(self, settings, cstore_job):
        objects = _make_minio_objects(2, ORG_ID, ALIAS_ID)
        minio = _make_minio_mock(objects)
        redis = _make_redis_mock()
        db_factory = _make_db_factory()

        with patch("dicom_scp.deliver.send_cstore", side_effect=RuntimeError("boom")):
            _process_deliver_job(cstore_job, settings, minio, redis, db_factory)

        assert not _delivered(db_factory)
        redis.lrem.assert_called_once()

    def test_stow_raise_does_not_advance(self, settings, dicomweb_job):
        import requests
        objects = _make_minio_objects(1, ORG_ID, ALIAS_ID)
        minio = _make_minio_mock(objects)
        redis = _make_redis_mock()
        db_factory = _make_db_factory()

        with patch("dicom_scp.deliver.send_dicomweb", side_effect=requests.HTTPError("403")):
            _process_deliver_job(dicomweb_job, settings, minio, redis, db_factory)

        assert not _delivered(db_factory)
        redis.lrem.assert_called_once()


# ── Zero files ────────────────────────────────────────────────────────────────────


class TestZeroFiles:
    def test_no_files_no_egress_no_status_change(self, settings, cstore_job):
        minio = MagicMock()
        minio.list_objects.return_value = []
        redis = _make_redis_mock()
        db_factory = _make_db_factory()

        with patch("dicom_scp.deliver.send_cstore") as mock_cstore, \
             patch("dicom_scp.deliver.send_dicomweb") as mock_stow:
            _process_deliver_job(cstore_job, settings, minio, redis, db_factory)

        mock_cstore.assert_not_called()
        mock_stow.assert_not_called()
        db_factory._cursor.execute.assert_not_called()
        redis.lrem.assert_called_once()

    def test_no_files_correct_prefix_queried(self, settings, cstore_job):
        minio = MagicMock()
        minio.list_objects.return_value = []
        redis = _make_redis_mock()
        db_factory = _make_db_factory()

        _process_deliver_job(cstore_job, settings, minio, redis, db_factory)

        minio.list_objects.assert_called_once_with(
            "anonymised", prefix=f"{ORG_ID}/{ALIAS_ID}/", recursive=True
        )


# ── Worker loop ─────────────────────────────────────────────────────────────────


class TestDeliverWorkerLoop:
    def test_worker_exits_when_stop_event_set(self, settings):
        stop_event = threading.Event()
        redis = MagicMock()
        redis.blmove.return_value = None
        minio = MagicMock()
        db_factory = _make_db_factory()

        stop_event.set()

        t = threading.Thread(
            target=run_deliver_worker,
            args=(stop_event, redis, minio, db_factory, settings),
            daemon=True,
        )
        t.start()
        t.join(timeout=2.0)
        assert not t.is_alive()

    def test_worker_processes_job_from_queue(self, settings, cstore_job):
        stop_event = threading.Event()
        redis = MagicMock()
        minio = MagicMock()
        minio.list_objects.return_value = []  # 0 files — simplest processing path
        db_factory = _make_db_factory()

        call_count = 0

        def _blmove_side_effect(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return cstore_job
            stop_event.set()
            return None

        redis.blmove.side_effect = _blmove_side_effect
        redis.lrem.return_value = 1

        t = threading.Thread(
            target=run_deliver_worker,
            args=(stop_event, redis, minio, db_factory, settings),
            daemon=True,
        )
        t.start()
        t.join(timeout=5.0)

        assert not t.is_alive()
        assert redis.blmove.call_count >= 1
        redis.lrem.assert_called()
