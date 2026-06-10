"""Tests for result_engine.result_ingest — RESULT_INGEST_JOBS consumer logic."""

import io
import json
from unittest.mock import MagicMock, patch

import pydicom
import pytest
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian

from result_engine.result_ingest import (
    _get_delivery_target,
    process_result_ingest_job,
)

# ── Fixtures / helpers ────────────────────────────────────────────────────────

ALIAS_ID = "550e8400-e29b-41d4-a716-446655440001"
ORG_ID = "demo-org"
STUDY_ID = 42
SOP_UID = "1.2.3.4.5.6.7"
MINIO_KEY = f"anonymised/{ORG_ID}/{ALIAS_ID}/results/{SOP_UID}.dcm"


def _make_dicom_bytes(
    patient_name: str = "ANON",
    patient_id: str = "ANON_ID",
    sop_uid: str = SOP_UID,
    sop_class_uid: str = "1.2.840.10008.5.1.4.1.1.88.33",  # Comprehensive SR
) -> bytes:
    """Build minimal valid DICOM Part-10 bytes."""
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = sop_class_uid
    file_meta.MediaStorageSOPInstanceUID = sop_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = sop_class_uid
    ds.SOPInstanceUID = sop_uid
    ds.PatientName = patient_name
    ds.PatientID = patient_id
    ds.StudyInstanceUID = "1.2.3"
    ds.is_implicit_VR = False
    ds.is_little_endian = True

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def _make_job(**overrides) -> dict:
    base = {
        "study_id": STUDY_ID,
        "alias_id": ALIAS_ID,
        "org_id": ORG_ID,
        "sop_uid": SOP_UID,
        "sop_class_uid": "1.2.840.10008.5.1.4.1.1.88.33",
        "minio_key": MINIO_KEY,
        "source_ae_title": "HOSPITALAE",
        "source_host": "10.0.0.1",
        "source_port": 11112,
    }
    base.update(overrides)
    return base


def _make_settings(**overrides) -> MagicMock:
    s = MagicMock()
    s.minio_bucket_anonymised = "anonymised"
    s.minio_bucket_processed = "processed"
    for k, v in overrides.items():
        setattr(s, k, v)
    return s


def _make_minio_response(data: bytes) -> MagicMock:
    resp = MagicMock()
    resp.read.return_value = data
    resp.close = MagicMock()
    resp.release_conn = MagicMock()
    return resp


def _make_cursor(fetchone_value=None, rowcount: int = 1) -> MagicMock:
    cur = MagicMock()
    cur.fetchone.return_value = fetchone_value
    cur.rowcount = rowcount
    cur.__enter__ = lambda s: s
    cur.__exit__ = MagicMock(return_value=False)
    return cur


def _make_conn(cursor: MagicMock | None = None) -> MagicMock:
    if cursor is None:
        cursor = _make_cursor()
    conn = MagicMock()
    conn.cursor.return_value = cursor
    conn.__enter__ = lambda s: s
    conn.__exit__ = MagicMock(return_value=False)
    conn.close = MagicMock()
    return conn


# ── reidentify_result integration tests (via reidentify_dicom) ────────────────


class TestReidentifyResultInjectsPhiAndPreservesTags:
    """Tests for the PHI re-injection behaviour used by result_ingest."""

    def test_reinjects_phi_tags(self):
        """PatientName, PatientID, StudyInstanceUID are written into the output DICOM."""
        from result_engine.reidentify import reidentify_dicom

        raw = _make_dicom_bytes(patient_name="ANON", patient_id="ANON_ID")
        phi = {
            "PatientName": "Smith^Jane",
            "PatientID": "MRN-1234",
            "StudyInstanceUID": "9.8.7.6.5",
        }

        result = reidentify_dicom(raw, phi)
        ds = pydicom.dcmread(io.BytesIO(result))

        assert str(ds.PatientName) == "Smith^Jane"
        assert ds.PatientID == "MRN-1234"
        assert ds.StudyInstanceUID == "9.8.7.6.5"

    def test_preserves_private_tags(self):
        """Private tags (vendor AI metadata) survive PHI re-injection."""
        from result_engine.reidentify import reidentify_dicom

        file_meta = FileMetaDataset()
        file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.88.33"
        file_meta.MediaStorageSOPInstanceUID = SOP_UID
        file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

        ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)
        ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.88.33"
        ds.SOPInstanceUID = SOP_UID
        ds.PatientName = "ANON"
        ds.is_implicit_VR = False
        ds.is_little_endian = True

        # Add a private block with a known value
        private_block = ds.private_block(0x0009, "TestCreator", create=True)
        private_block.add_new(0x01, "LO", "AI_VENDOR_VALUE")

        buf = io.BytesIO()
        ds.save_as(buf, enforce_file_format=True)
        raw = buf.getvalue()

        phi = {"PatientName": "Smith^John"}
        result = reidentify_dicom(raw, phi)

        out_ds = pydicom.dcmread(io.BytesIO(result))
        assert str(out_ds.PatientName) == "Smith^John"
        # Private creator and private data element must survive
        assert (0x0009, 0x0010) in out_ds or any(
            tag.group == 0x0009 for tag in out_ds
        ), "Private tags were stripped during reidentify"

    def test_raises_on_ledger_404(self):
        """HTTPStatusError from the Secure Ledger propagates out of the ledger client."""
        import httpx
        from result_engine.ledger_client import LedgerClient

        ledger = LedgerClient.__new__(LedgerClient)
        mock_client = MagicMock()
        ledger._client = mock_client

        error_response = MagicMock()
        error_response.status_code = 404
        error_response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "Not Found", request=MagicMock(), response=error_response
        )
        mock_client.get.return_value = error_response

        with pytest.raises(httpx.HTTPStatusError):
            ledger.lookup(org_id=ORG_ID, alias_id=ALIAS_ID)


# ── process_result_ingest_job ─────────────────────────────────────────────────


class TestProcessResultIngestHappyPath:
    """result_return_enabled=True → C-STORE succeeds → ai_result_delivered."""

    def test_happy_path_delivered(self):
        dicom_bytes = _make_dicom_bytes()

        minio = MagicMock()
        minio.get_object.return_value = _make_minio_response(dicom_bytes)

        # _get_delivery_target DB call: routing rule row
        rule_cursor = _make_cursor(fetchone_value=(True, None))  # enabled, no override
        rule_conn = _make_conn(rule_cursor)

        # _update_status DB call for ai_result_delivered
        status_cursor = _make_cursor()
        status_conn = _make_conn(status_cursor)

        call_count = [0]

        def db_factory():
            call_count[0] += 1
            if call_count[0] == 1:
                return rule_conn
            return status_conn

        ledger = MagicMock()
        ledger.lookup.return_value = {"PatientName": "Smith^John", "PatientID": "MRN-1"}
        audit = MagicMock()
        rdb = MagicMock()

        with patch("result_engine.result_ingest._cstore_result") as mock_cstore:
            process_result_ingest_job(
                _make_job(),
                db_factory=db_factory,
                minio_client=minio,
                redis_client=rdb,
                settings=_make_settings(),
                ledger_client=ledger,
                audit_client=audit,
            )

        # C-STORE was called
        mock_cstore.assert_called_once()
        # Status updated to ai_result_delivered
        status_cursor.execute.assert_called_once()
        assert "ai_result_delivered" in str(status_cursor.execute.call_args)
        # Audit event recorded
        audit.record.assert_called_once()
        audit_kwargs = audit.record.call_args.kwargs or {}
        event = audit_kwargs.get("event_type") or audit.record.call_args.args[0]
        assert "delivered" in event
        # Job NOT re-enqueued
        rdb.lpush.assert_not_called()

    def test_dicomweb_override_delivered_via_stow(self):
        """A dicomweb result-return override delivers via STOW-RS, not C-STORE."""
        dicom_bytes = _make_dicom_bytes()

        minio = MagicMock()
        minio.get_object.return_value = _make_minio_response(dicom_bytes)

        override = {"protocol": "dicomweb", "endpoint_url": "https://pacs.example.com/dicomweb"}
        rule_cursor = _make_cursor(fetchone_value=(True, override))
        rule_conn = _make_conn(rule_cursor)
        status_cursor = _make_cursor()
        status_conn = _make_conn(status_cursor)

        call_count = [0]

        def db_factory():
            call_count[0] += 1
            return rule_conn if call_count[0] == 1 else status_conn

        ledger = MagicMock()
        ledger.lookup.return_value = {"PatientName": "Smith^John", "PatientID": "MRN-1"}
        audit = MagicMock()
        rdb = MagicMock()

        with patch("result_engine.result_ingest.send_dicomweb") as mock_stow, \
             patch("result_engine.result_ingest._cstore_result") as mock_cstore:
            process_result_ingest_job(
                _make_job(),
                db_factory=db_factory,
                minio_client=minio,
                redis_client=rdb,
                settings=_make_settings(),
                ledger_client=ledger,
                audit_client=audit,
            )

        mock_cstore.assert_not_called()
        mock_stow.assert_called_once()
        args, _ = mock_stow.call_args
        assert args[1] == "https://pacs.example.com/dicomweb"
        assert args[2] is None
        assert "ai_result_delivered" in str(status_cursor.execute.call_args)
        rdb.lpush.assert_not_called()


class TestProcessResultIngestDeliveryDisabled:
    """result_return_enabled=False → MinIO only, no C-STORE → ai_result_available."""

    def test_no_cstore_when_disabled(self):
        dicom_bytes = _make_dicom_bytes()

        minio = MagicMock()
        minio.get_object.return_value = _make_minio_response(dicom_bytes)

        # Routing rule: delivery disabled
        rule_cursor = _make_cursor(fetchone_value=(False, None))
        rule_conn = _make_conn(rule_cursor)

        status_cursor = _make_cursor()
        status_conn = _make_conn(status_cursor)

        call_count = [0]

        def db_factory():
            call_count[0] += 1
            if call_count[0] == 1:
                return rule_conn
            return status_conn

        ledger = MagicMock()
        ledger.lookup.return_value = {"PatientName": "Jones^Bob"}
        audit = MagicMock()
        rdb = MagicMock()

        with patch("result_engine.result_ingest._cstore_result") as mock_cstore:
            process_result_ingest_job(
                _make_job(),
                db_factory=db_factory,
                minio_client=minio,
                redis_client=rdb,
                settings=_make_settings(),
                ledger_client=ledger,
                audit_client=audit,
            )

        # C-STORE must NOT be called
        mock_cstore.assert_not_called()
        # Status must be ai_result_available
        assert "ai_result_available" in str(status_cursor.execute.call_args)
        # Audit event recorded
        audit.record.assert_called_once()
        # No re-enqueue
        rdb.lpush.assert_not_called()


class TestProcessResultIngestDeliveryFailureReenqueues:
    """C-STORE raises → job is re-enqueued to RESULT_INGEST_JOBS with retry_count+1."""

    def test_reenqueues_on_cstore_failure(self):
        from shared.queue_names import RESULT_INGEST_JOBS

        dicom_bytes = _make_dicom_bytes()

        minio = MagicMock()
        minio.get_object.return_value = _make_minio_response(dicom_bytes)

        rule_cursor = _make_cursor(fetchone_value=(True, None))
        rule_conn = _make_conn(rule_cursor)

        def db_factory():
            return rule_conn

        ledger = MagicMock()
        ledger.lookup.return_value = {"PatientName": "Doe^Jane"}
        audit = MagicMock()
        rdb = MagicMock()

        with patch(
            "result_engine.result_ingest._cstore_result",
            side_effect=RuntimeError("PACS unreachable"),
        ):
            process_result_ingest_job(
                _make_job(retry_count=0),
                db_factory=db_factory,
                minio_client=minio,
                redis_client=rdb,
                settings=_make_settings(),
                ledger_client=ledger,
                audit_client=audit,
            )

        # Job must be re-enqueued
        rdb.lpush.assert_called_once()
        queue_name, raw = rdb.lpush.call_args.args
        assert queue_name == RESULT_INGEST_JOBS
        re_job = json.loads(raw)
        assert re_job["retry_count"] == 1


class TestProcessResultIngestMaxRetriesMarksFailed:
    """retry_count >= _MAX_RETRIES → ai_result_failed, no C-STORE attempt."""

    def test_marks_failed_at_max_retries(self):
        dicom_bytes = _make_dicom_bytes()

        minio = MagicMock()
        minio.get_object.return_value = _make_minio_response(dicom_bytes)

        rule_cursor = _make_cursor(fetchone_value=(True, None))
        rule_conn = _make_conn(rule_cursor)

        status_cursor = _make_cursor()
        status_conn = _make_conn(status_cursor)

        call_count = [0]

        def db_factory():
            call_count[0] += 1
            if call_count[0] == 1:
                return rule_conn
            return status_conn

        ledger = MagicMock()
        ledger.lookup.return_value = {"PatientName": "Test^User"}
        audit = MagicMock()
        rdb = MagicMock()

        with patch("result_engine.result_ingest._cstore_result") as mock_cstore:
            process_result_ingest_job(
                _make_job(retry_count=3),   # _MAX_RETRIES = 3
                db_factory=db_factory,
                minio_client=minio,
                redis_client=rdb,
                settings=_make_settings(),
                ledger_client=ledger,
                audit_client=audit,
            )

        # C-STORE must NOT be attempted
        mock_cstore.assert_not_called()
        # Status must be ai_result_failed
        assert "ai_result_failed" in str(status_cursor.execute.call_args)
        # No re-enqueue
        rdb.lpush.assert_not_called()


# ── _get_delivery_target ──────────────────────────────────────────────────────


class TestGetDeliveryTarget:
    def _make_rule_conn(self, fetchone_value):
        cur = _make_cursor(fetchone_value=fetchone_value)
        return _make_conn(cur), cur

    def test_no_rule_returns_source_ae(self):
        conn, _ = self._make_rule_conn(None)
        job = _make_job()

        enabled, protocol, ae, host, port, url = _get_delivery_target(job, lambda: conn)

        assert enabled is True
        assert protocol == "cstore"
        assert ae == "HOSPITALAE"
        assert host == "10.0.0.1"
        assert port == 11112
        assert url is None

    def test_rule_disabled_returns_false(self):
        conn, _ = self._make_rule_conn((False, None))
        job = _make_job()

        enabled, protocol, ae, host, port, url = _get_delivery_target(job, lambda: conn)

        assert enabled is False
        assert ae is None
        assert host is None
        assert port is None
        assert url is None

    def test_rule_with_override_ae(self):
        override = {"ae_title": "OVERRIDEAE", "host": "192.168.1.1", "port": 11113}
        conn, _ = self._make_rule_conn((True, override))
        job = _make_job()

        enabled, protocol, ae, host, port, url = _get_delivery_target(job, lambda: conn)

        assert enabled is True
        assert protocol == "cstore"
        assert ae == "OVERRIDEAE"
        assert host == "192.168.1.1"
        assert port == 11113
        assert url is None

    def test_rule_with_dicomweb_override(self):
        override = {"protocol": "dicomweb", "endpoint_url": "https://pacs.example.com/dicomweb"}
        conn, _ = self._make_rule_conn((True, override))
        job = _make_job()

        enabled, protocol, ae, host, port, url = _get_delivery_target(job, lambda: conn)

        assert enabled is True
        assert protocol == "dicomweb"
        assert url == "https://pacs.example.com/dicomweb"
        assert ae is None and host is None and port is None

    def test_db_failure_falls_back_to_source_ae(self):
        """If DB query raises, defaults to source AE from job (enabled=True)."""
        def bad_db_factory():
            conn = MagicMock()
            conn.__enter__ = lambda s: s
            conn.__exit__ = MagicMock(return_value=False)
            conn.close = MagicMock()
            conn.cursor.side_effect = Exception("DB unreachable")
            return conn

        job = _make_job()
        enabled, protocol, ae, host, port, url = _get_delivery_target(job, bad_db_factory)

        assert enabled is True
        assert protocol == "cstore"
        assert ae == "HOSPITALAE"
