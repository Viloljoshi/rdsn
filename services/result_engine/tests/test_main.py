"""Tests for result_engine.main — BLMOVE worker logic."""

import io
import json
from contextlib import contextmanager
from unittest.mock import MagicMock, call, patch

import pytest
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian

from result_engine.main import (
    _get_study_status,
    _process_job,
    _recover_orphaned_jobs,
    _update_ai_completed,
    _update_reidentifying,
)

ORG_ID = "demo-org"
ALIAS_ID = "550e8400-e29b-41d4-a716-446655440000"
RESULT_KEY = f"results/{ORG_ID}/{ALIAS_ID}/result.dcm"


def _make_dicom_bytes() -> bytes:
    """Build minimal valid DICOM Part-10 bytes."""
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    file_meta.MediaStorageSOPInstanceUID = "1.2.3.4.5"
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = "1.2.3.4.5"
    ds.PatientName = "ANON"
    ds.PatientID = "ANON_ID"
    ds.is_implicit_VR = False
    ds.is_little_endian = True

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def _make_cursor(status: str | None) -> MagicMock:
    cursor = MagicMock()
    cursor.fetchone.return_value = (status,) if status is not None else None
    cursor.rowcount = 1
    cursor.__enter__ = lambda s: s
    cursor.__exit__ = MagicMock(return_value=False)
    return cursor


def _make_conn(status: str | None = "results_received", rowcount: int = 1) -> MagicMock:
    cursor = _make_cursor(status)
    cursor.rowcount = rowcount
    conn = MagicMock()
    conn.cursor.return_value = cursor
    conn.__enter__ = lambda s: s
    conn.__exit__ = MagicMock(return_value=False)
    return conn


def _make_minio_response(data: bytes) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = data
    resp.close = MagicMock()
    resp.release_conn = MagicMock()
    return resp


def _make_settings() -> MagicMock:
    s = MagicMock()
    s.org_id = ORG_ID
    return s


# ── DB helper unit tests ──────────────────────────────────────────────────────


class TestGetStudyStatus:
    def test_returns_status_string(self):
        conn = _make_conn("results_received")
        result = _get_study_status(conn, ORG_ID, ALIAS_ID)
        assert result == "results_received"

    def test_returns_none_when_no_row(self):
        conn = _make_conn(None)
        conn.cursor.return_value.fetchone.return_value = None
        result = _get_study_status(conn, ORG_ID, ALIAS_ID)
        assert result is None


class TestUpdateReidentifying:
    def test_returns_true_when_row_updated(self):
        conn = _make_conn(rowcount=1)
        result = _update_reidentifying(conn, ORG_ID, ALIAS_ID)
        assert result is True

    def test_returns_false_when_no_row_updated(self):
        conn = _make_conn(rowcount=0)
        result = _update_reidentifying(conn, ORG_ID, ALIAS_ID)
        assert result is False

    def test_executes_correct_sql(self):
        conn = _make_conn()
        _update_reidentifying(conn, ORG_ID, ALIAS_ID)
        call_args = conn.cursor.return_value.execute.call_args
        sql = call_args.args[0]
        params = call_args.args[1]
        assert "UPDATE studies" in sql
        assert "reidentifying" in str(params)
        assert "results_received" in str(params)


class TestUpdateAiCompleted:
    def test_succeeds_when_one_row_updated(self):
        conn = _make_conn(rowcount=1)
        # Should not raise
        _update_ai_completed(conn, ORG_ID, ALIAS_ID)

    def test_raises_when_no_row_updated(self):
        conn = _make_conn(rowcount=0)
        with pytest.raises(RuntimeError, match="expected 1 updated row"):
            _update_ai_completed(conn, ORG_ID, ALIAS_ID)

    def test_executes_correct_sql(self):
        conn = _make_conn()
        _update_ai_completed(conn, ORG_ID, ALIAS_ID)
        call_args = conn.cursor.return_value.execute.call_args
        sql = call_args.args[0]
        params = call_args.args[1]
        assert "UPDATE studies" in sql
        assert "ai_completed" in str(params)


# ── _process_job ──────────────────────────────────────────────────────────────


def _make_job(is_dicom: bool = True) -> tuple[bytes, dict]:
    job = {
        "org_id": ORG_ID,
        "alias_id": ALIAS_ID,
        "result_key": RESULT_KEY,
        "is_dicom": is_dicom,
    }
    return json.dumps(job).encode(), job


class TestProcessJob:
    def _db_factory_sequence(self, connections: list) -> callable:
        """Return a db_factory that yields connections in sequence."""
        it = iter(connections)

        def db_factory():
            return next(it)

        return db_factory

    def test_dicom_happy_path_stores_reidentified_result(self):
        """DICOM result: PHI injected, stored in processed bucket, status ai_completed."""
        raw_job, _ = _make_job(is_dicom=True)
        dicom_bytes = _make_dicom_bytes()
        phi = {"PatientName": "Smith^John", "PatientID": "MRN-1"}

        # Connections: update_reidentifying, study_instance_uid lookup, ai_completed
        conn1 = _make_conn(rowcount=1)   # update_reidentifying
        conn2 = MagicMock()              # study_instance_uid lookup
        conn2.__enter__ = lambda s: s
        conn2.__exit__ = MagicMock(return_value=False)
        uid_cursor = MagicMock()
        uid_cursor.fetchone.return_value = ("1.2.3",)
        uid_cursor.__enter__ = lambda s: s
        uid_cursor.__exit__ = MagicMock(return_value=False)
        conn2.cursor.return_value = uid_cursor
        conn3 = _make_conn(rowcount=1)   # update_ai_completed

        minio = MagicMock()
        minio.get_object.return_value = _make_minio_response(dicom_bytes)
        rdb = MagicMock()
        rdb.lrem.return_value = 1

        ledger = MagicMock()
        ledger.lookup.return_value = phi
        audit = MagicMock()

        with patch("result_engine.main.publish_study_status"):
            _process_job(
                raw_job,
                _make_settings(),
                minio,
                rdb,
                self._db_factory_sequence([conn1, conn2, conn3]),
                ledger,
                audit,
            )

        minio.put_object.assert_called_once()
        call_kwargs = minio.put_object.call_args
        assert call_kwargs.args[0] == "processed"
        assert call_kwargs.args[1].endswith("ai_result.dcm")
        rdb.lrem.assert_called_once()
        audit.record.assert_called_once()
        _, audit_kwargs = audit.record.call_args
        assert audit_kwargs.get("event_type") == "study_ai_completed" or \
               audit.record.call_args.args[0] == "study_ai_completed"

    def test_binary_happy_path_stores_result_without_phi_injection(self):
        """Non-DICOM result: stored as-is in processed bucket, ledger not called."""
        raw_job, _ = _make_job(is_dicom=False)
        raw_job_dict = json.loads(raw_job)
        raw_job_dict["result_key"] = f"results/{ORG_ID}/{ALIAS_ID}/result.bin"
        raw_job = json.dumps(raw_job_dict).encode()

        binary_bytes = b"NOT_A_DICOM_RESULT" * 10

        conn1 = _make_conn(rowcount=1)
        conn2 = MagicMock()
        conn2.__enter__ = lambda s: s
        conn2.__exit__ = MagicMock(return_value=False)
        uid_cursor = MagicMock()
        uid_cursor.fetchone.return_value = ("1.2.3",)
        uid_cursor.__enter__ = lambda s: s
        uid_cursor.__exit__ = MagicMock(return_value=False)
        conn2.cursor.return_value = uid_cursor
        conn3 = _make_conn(rowcount=1)

        minio = MagicMock()
        minio.get_object.return_value = _make_minio_response(binary_bytes)
        rdb = MagicMock()
        rdb.lrem.return_value = 1

        ledger = MagicMock()
        audit = MagicMock()

        with patch("result_engine.main.publish_study_status"):
            _process_job(
                raw_job,
                _make_settings(),
                minio,
                rdb,
                self._db_factory_sequence([conn1, conn2, conn3]),
                ledger,
                audit,
            )

        # Ledger not called for non-DICOM
        ledger.lookup.assert_not_called()
        minio.put_object.assert_called_once()
        put_args = minio.put_object.call_args.args
        assert put_args[1].endswith("ai_result.bin")

    def test_skips_job_when_status_not_results_received(self):
        """Status check fails (not results_received) → job discarded, no MinIO write."""
        raw_job, _ = _make_job()
        conn1 = _make_conn(rowcount=0)  # _update_reidentifying returns False

        minio = MagicMock()
        rdb = MagicMock()
        rdb.lrem.return_value = 1

        _process_job(
            raw_job,
            _make_settings(),
            minio,
            rdb,
            self._db_factory_sequence([conn1]),
            MagicMock(),
            MagicMock(),
        )

        minio.get_object.assert_not_called()
        minio.put_object.assert_not_called()
        rdb.lrem.assert_called_once()

    def test_minio_get_object_failure_propagates(self):
        """MinIO failure during result fetch propagates so job stays in processing."""
        raw_job, _ = _make_job()
        conn1 = _make_conn(rowcount=1)
        conn2 = MagicMock()
        conn2.__enter__ = lambda s: s
        conn2.__exit__ = MagicMock(return_value=False)
        uid_cursor = MagicMock()
        uid_cursor.fetchone.return_value = None
        uid_cursor.__enter__ = lambda s: s
        uid_cursor.__exit__ = MagicMock(return_value=False)
        conn2.cursor.return_value = uid_cursor

        minio = MagicMock()
        minio.get_object.side_effect = RuntimeError("MinIO unavailable")
        rdb = MagicMock()

        with pytest.raises(RuntimeError, match="MinIO unavailable"):
            _process_job(
                raw_job,
                _make_settings(),
                minio,
                rdb,
                self._db_factory_sequence([conn1, conn2]),
                MagicMock(),
                MagicMock(),
            )

        rdb.lrem.assert_not_called()


# ── _recover_orphaned_jobs ────────────────────────────────────────────────────


class TestRecoverOrphanedJobs:
    def _make_raw_job(self) -> bytes:
        return json.dumps({"org_id": ORG_ID, "alias_id": ALIAS_ID}).encode()

    def test_no_op_when_processing_queue_empty(self):
        rdb = MagicMock()
        rdb.lrange.return_value = []

        _recover_orphaned_jobs(rdb, MagicMock(), ORG_ID)

        rdb.lpush.assert_not_called()
        rdb.lrem.assert_not_called()

    def test_requeues_job_when_no_db_row(self):
        raw_job = self._make_raw_job()
        rdb = MagicMock()
        rdb.lrange.return_value = [raw_job]

        conn = _make_conn(None)
        conn.cursor.return_value.fetchone.return_value = None

        _recover_orphaned_jobs(rdb, lambda: conn, ORG_ID)

        rdb.lpush.assert_called_once()
        rdb.lrem.assert_called_once()

    def test_removes_completed_job_from_queue(self):
        raw_job = self._make_raw_job()
        rdb = MagicMock()
        rdb.lrange.return_value = [raw_job]

        conn = _make_conn("ai_completed")

        _recover_orphaned_jobs(rdb, lambda: conn, ORG_ID)

        rdb.lpush.assert_not_called()
        rdb.lrem.assert_called_once()

    def test_requeues_in_progress_job(self):
        raw_job = self._make_raw_job()
        rdb = MagicMock()
        rdb.lrange.return_value = [raw_job]

        conn = _make_conn("reidentifying")

        _recover_orphaned_jobs(rdb, lambda: conn, ORG_ID)

        rdb.lpush.assert_called_once()
        rdb.lrem.assert_called_once()
