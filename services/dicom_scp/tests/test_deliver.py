"""Tests for the DICOM SCP deliver SCU worker.

All external dependencies (MinIO, Redis, psycopg2, pynetdicom AE) are mocked —
these tests verify the deliver worker logic in isolation.

Scenarios covered:
- Happy path: 3 files delivered successfully → status advances to 'delivered'
- Error path: send_c_store returns None mid-batch → status NOT advanced
- Edge case: 0 files in MinIO → warning logged, status NOT advanced
- Edge case: ae.associate returns non-established association → no sends attempted
"""

import io
import json
import threading
import uuid
from unittest.mock import MagicMock, call, patch

import pydicom
import pytest

from dicom_scp.config import DicomScpSettings
from dicom_scp.deliver import _advance_to_delivered, _process_deliver_job, run_deliver_worker

ORG_ID = "demo-org"
ALIAS_ID = str(uuid.uuid4())
DEST_AE = "REMOTE_PACS"
DEST_HOST = "pacs.example.com"
DEST_PORT = 11112


# ── Fixtures ───────────────────────────────────────────────────────────────────


@pytest.fixture
def settings(monkeypatch):
    monkeypatch.setenv("MINIO_ACCESS_KEY", "minioadmin")
    monkeypatch.setenv("MINIO_SECRET_KEY", "miniopassword")
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost/test")
    monkeypatch.setenv("REDIS_URL", "redis://:testpassword@localhost:6379/0")
    return DicomScpSettings(org_id=ORG_ID)


@pytest.fixture
def sample_job():
    return json.dumps({
        "org_id": ORG_ID,
        "alias_id": ALIAS_ID,
        "destination_ae": DEST_AE,
        "destination_host": DEST_HOST,
        "destination_port": DEST_PORT,
        "actor": "test-user@example.com",
    }).encode()


def _make_fake_dicom_bytes() -> bytes:
    """Return a minimal valid DICOM dataset as bytes."""
    ds = pydicom.Dataset()
    ds.file_meta = pydicom.Dataset()
    ds.file_meta.TransferSyntaxUID = "1.2.840.10008.1.2.1"
    ds.file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.file_meta.MediaStorageSOPInstanceUID = pydicom.uid.generate_uid()
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = pydicom.uid.generate_uid()
    ds.is_implicit_VR = False
    ds.is_little_endian = True
    buf = io.BytesIO()
    pydicom.dcmwrite(buf, ds, write_like_original=False)
    return buf.getvalue()


def _make_minio_objects(n: int, org_id: str, alias_id: str) -> list:
    """Return a list of mock MinIO objects."""
    objs = []
    for i in range(n):
        obj = MagicMock()
        obj.object_name = f"{org_id}/{alias_id}/file_{i}.dcm"
        objs.append(obj)
    return objs


def _make_minio_mock(objects: list, dicom_bytes: bytes) -> MagicMock:
    """Return a MinIO client mock that returns ``objects`` from list_objects
    and ``dicom_bytes`` from get_object."""
    minio = MagicMock()
    minio.list_objects.return_value = objects

    def _get_object(bucket, key):
        response = MagicMock()
        response.read.return_value = dicom_bytes
        return response

    minio.get_object.side_effect = _get_object
    return minio


def _make_db_factory():
    """Return a db_factory that yields a mock psycopg2 connection."""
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


# ── Tests ──────────────────────────────────────────────────────────────────────


class TestHappyPath:
    """3 files sent successfully → status advances to 'delivered'."""

    def test_status_advanced_to_delivered(self, settings, sample_job):
        dicom_bytes = _make_fake_dicom_bytes()
        objects = _make_minio_objects(3, ORG_ID, ALIAS_ID)
        minio = _make_minio_mock(objects, dicom_bytes)
        redis = _make_redis_mock()
        db_factory = _make_db_factory()

        # Mock send_c_store returning success status (Status=0x0000)
        success_status = MagicMock()
        success_status.Status = 0x0000

        mock_assoc = MagicMock()
        mock_assoc.is_established = True
        mock_assoc.send_c_store.return_value = success_status

        with patch("dicom_scp.deliver.AE") as mock_ae_cls:
            mock_ae_instance = MagicMock()
            mock_ae_cls.return_value = mock_ae_instance
            mock_ae_instance.associate.return_value = mock_assoc

            _process_deliver_job(sample_job, settings, minio, redis, db_factory)

        # send_c_store called once per file
        assert mock_assoc.send_c_store.call_count == 3
        # assoc.release called exactly once
        mock_assoc.release.assert_called_once()
        # DB update was called (via _advance_to_delivered)
        db_factory._cursor.execute.assert_called()
        sql_args = db_factory._cursor.execute.call_args
        assert "delivered" in str(sql_args)
        # LREM called to remove job from processing queue
        redis.lrem.assert_called_once()
        # publish_study_status now uses HTTP POST (not Redis publish) — no redis.publish assertion

    def test_ae_created_with_correct_ae_title(self, settings, sample_job):
        dicom_bytes = _make_fake_dicom_bytes()
        objects = _make_minio_objects(1, ORG_ID, ALIAS_ID)
        minio = _make_minio_mock(objects, dicom_bytes)
        redis = _make_redis_mock()
        db_factory = _make_db_factory()

        success_status = MagicMock()
        success_status.Status = 0x0000

        mock_assoc = MagicMock()
        mock_assoc.is_established = True
        mock_assoc.send_c_store.return_value = success_status

        with patch("dicom_scp.deliver.AE") as mock_ae_cls:
            mock_ae_instance = MagicMock()
            mock_ae_cls.return_value = mock_ae_instance
            mock_ae_instance.associate.return_value = mock_assoc

            _process_deliver_job(sample_job, settings, minio, redis, db_factory)

        mock_ae_cls.assert_called_once_with(ae_title=settings.dicom_ae_title)

    def test_associate_called_with_correct_target(self, settings, sample_job):
        dicom_bytes = _make_fake_dicom_bytes()
        objects = _make_minio_objects(1, ORG_ID, ALIAS_ID)
        minio = _make_minio_mock(objects, dicom_bytes)
        redis = _make_redis_mock()
        db_factory = _make_db_factory()

        success_status = MagicMock()
        success_status.Status = 0x0000

        mock_assoc = MagicMock()
        mock_assoc.is_established = True
        mock_assoc.send_c_store.return_value = success_status

        with patch("dicom_scp.deliver.AE") as mock_ae_cls:
            mock_ae_instance = MagicMock()
            mock_ae_cls.return_value = mock_ae_instance
            mock_ae_instance.associate.return_value = mock_assoc

            _process_deliver_job(sample_job, settings, minio, redis, db_factory)

        call_kwargs = mock_ae_instance.associate.call_args
        assert call_kwargs.args[0] == DEST_HOST
        assert call_kwargs.args[1] == DEST_PORT
        assert call_kwargs.kwargs.get("ae_title") == DEST_AE


class TestSendCStoreNone:
    """send_c_store returns None (connection lost) → status NOT advanced."""

    def test_status_not_advanced_on_none(self, settings, sample_job):
        dicom_bytes = _make_fake_dicom_bytes()
        objects = _make_minio_objects(3, ORG_ID, ALIAS_ID)
        minio = _make_minio_mock(objects, dicom_bytes)
        redis = _make_redis_mock()
        db_factory = _make_db_factory()

        mock_assoc = MagicMock()
        mock_assoc.is_established = True
        # Return None to simulate connection loss
        mock_assoc.send_c_store.return_value = None

        with patch("dicom_scp.deliver.AE") as mock_ae_cls:
            mock_ae_instance = MagicMock()
            mock_ae_cls.return_value = mock_ae_instance
            mock_ae_instance.associate.return_value = mock_assoc

            _process_deliver_job(sample_job, settings, minio, redis, db_factory)

        # DB execute should NOT have been called with 'delivered'
        for c in db_factory._cursor.execute.call_args_list:
            assert "delivered" not in str(c), "status should not advance to delivered on None"

        # LREM still called (job removed from processing queue)
        redis.lrem.assert_called_once()

    def test_send_stops_after_none(self, settings, sample_job):
        """Worker stops sending remaining files after connection loss."""
        dicom_bytes = _make_fake_dicom_bytes()
        objects = _make_minio_objects(3, ORG_ID, ALIAS_ID)
        minio = _make_minio_mock(objects, dicom_bytes)
        redis = _make_redis_mock()
        db_factory = _make_db_factory()

        mock_assoc = MagicMock()
        mock_assoc.is_established = True
        mock_assoc.send_c_store.return_value = None

        with patch("dicom_scp.deliver.AE") as mock_ae_cls:
            mock_ae_instance = MagicMock()
            mock_ae_cls.return_value = mock_ae_instance
            mock_ae_instance.associate.return_value = mock_assoc

            _process_deliver_job(sample_job, settings, minio, redis, db_factory)

        # Should have stopped after first None, so send_c_store called exactly once
        assert mock_assoc.send_c_store.call_count == 1


class TestZeroFiles:
    """0 anonymised files in MinIO → warning logged, status NOT advanced."""

    def test_no_files_no_status_change(self, settings, sample_job):
        minio = MagicMock()
        minio.list_objects.return_value = []  # empty
        redis = _make_redis_mock()
        db_factory = _make_db_factory()

        with patch("dicom_scp.deliver.AE") as mock_ae_cls:
            _process_deliver_job(sample_job, settings, minio, redis, db_factory)

        # No association attempt
        mock_ae_cls.assert_not_called()
        # No DB update
        db_factory._cursor.execute.assert_not_called()
        # LREM still called
        redis.lrem.assert_called_once()

    def test_no_files_correct_prefix_queried(self, settings, sample_job):
        minio = MagicMock()
        minio.list_objects.return_value = []
        redis = _make_redis_mock()
        db_factory = _make_db_factory()

        with patch("dicom_scp.deliver.AE"):
            _process_deliver_job(sample_job, settings, minio, redis, db_factory)

        minio.list_objects.assert_called_once_with(
            "anonymised", prefix=f"{ORG_ID}/{ALIAS_ID}/", recursive=True
        )


class TestAssociationNotEstablished:
    """ae.associate returns non-established association → no sends attempted."""

    def test_no_send_on_failed_association(self, settings, sample_job):
        dicom_bytes = _make_fake_dicom_bytes()
        objects = _make_minio_objects(2, ORG_ID, ALIAS_ID)
        minio = _make_minio_mock(objects, dicom_bytes)
        redis = _make_redis_mock()
        db_factory = _make_db_factory()

        mock_assoc = MagicMock()
        mock_assoc.is_established = False

        with patch("dicom_scp.deliver.AE") as mock_ae_cls:
            mock_ae_instance = MagicMock()
            mock_ae_cls.return_value = mock_ae_instance
            mock_ae_instance.associate.return_value = mock_assoc

            _process_deliver_job(sample_job, settings, minio, redis, db_factory)

        # No C-STORE calls
        mock_assoc.send_c_store.assert_not_called()
        # Status NOT advanced
        for c in db_factory._cursor.execute.call_args_list:
            assert "delivered" not in str(c)
        # LREM called
        redis.lrem.assert_called_once()

    def test_release_not_called_on_failed_association(self, settings, sample_job):
        """release() should not be called when the association was never established."""
        dicom_bytes = _make_fake_dicom_bytes()
        objects = _make_minio_objects(2, ORG_ID, ALIAS_ID)
        minio = _make_minio_mock(objects, dicom_bytes)
        redis = _make_redis_mock()
        db_factory = _make_db_factory()

        mock_assoc = MagicMock()
        mock_assoc.is_established = False

        with patch("dicom_scp.deliver.AE") as mock_ae_cls:
            mock_ae_instance = MagicMock()
            mock_ae_cls.return_value = mock_ae_instance
            mock_ae_instance.associate.return_value = mock_assoc

            _process_deliver_job(sample_job, settings, minio, redis, db_factory)

        mock_assoc.release.assert_not_called()


class TestDeliverWorkerLoop:
    """run_deliver_worker integration with the BLMOVE loop."""

    def test_worker_exits_when_stop_event_set(self, settings):
        """Worker exits cleanly when stop_event is set before any BLMOVE."""
        stop_event = threading.Event()
        redis = MagicMock()
        # Return None (timeout) so the loop iterates
        redis.blmove.return_value = None
        minio = MagicMock()
        db_factory = _make_db_factory()

        # Set stop immediately so the loop body runs once then exits
        stop_event.set()

        t = threading.Thread(
            target=run_deliver_worker,
            args=(stop_event, redis, minio, db_factory, settings),
            daemon=True,
        )
        t.start()
        t.join(timeout=2.0)
        assert not t.is_alive(), "Worker thread should have exited"

    def test_worker_processes_job_from_queue(self, settings):
        """Worker dequeues a job and calls _process_deliver_job."""
        stop_event = threading.Event()
        redis = MagicMock()
        minio = MagicMock()
        minio.list_objects.return_value = []  # 0 files — simplest processing path
        db_factory = _make_db_factory()

        raw_job = json.dumps({
            "org_id": ORG_ID,
            "alias_id": ALIAS_ID,
            "destination_ae": DEST_AE,
            "destination_host": DEST_HOST,
            "destination_port": DEST_PORT,
            "actor": "test",
        }).encode()

        call_count = 0

        def _blmove_side_effect(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return raw_job  # first call returns a job
            stop_event.set()   # second call: signal stop
            return None

        redis.blmove.side_effect = _blmove_side_effect
        redis.lrem.return_value = 1

        with patch("dicom_scp.deliver.AE"):
            t = threading.Thread(
                target=run_deliver_worker,
                args=(stop_event, redis, minio, db_factory, settings),
                daemon=True,
            )
            t.start()
            t.join(timeout=5.0)

        assert not t.is_alive(), "Worker thread should have exited"
        # The job was picked up (blmove called at least once)
        assert redis.blmove.call_count >= 1
        # LREM was called for the processed job (0-file path still calls LREM)
        redis.lrem.assert_called()
