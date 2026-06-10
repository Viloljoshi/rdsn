"""Tests for edge_agent.results — poll → re-identify → deliver → ack."""

import io
import zipfile
from unittest.mock import MagicMock

import pydicom
import pytest
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from edge_agent import keymgr
from edge_agent.results import ResultPoller
from edge_agent.state import EdgeState, EdgeStatus
from edge_agent.vault import EdgeVault

ORG = "demo-org"


def _deid_dicom() -> bytes:
    fm = FileMetaDataset()
    fm.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.88.11"
    fm.MediaStorageSOPInstanceUID = generate_uid()
    fm.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(None, {}, file_meta=fm, preamble=b"\x00" * 128)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.88.11"
    ds.SOPInstanceUID = fm.MediaStorageSOPInstanceUID
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def _zip(*blobs) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i, b in enumerate(blobs):
            zf.writestr(f"{i}.dcm", b)
    return buf.getvalue()


@pytest.fixture
def env(tmp_path):
    master = keymgr.generate_master_key()
    vault = EdgeVault(str(tmp_path / "vault.db"), master)
    state = EdgeState(str(tmp_path / "state.db"))
    return master, vault, state


def _forwarded_study(state):
    row = state.register_study("sk-1", ORG, modality="MR")
    for frm, to in [
        (EdgeStatus.PENDING, EdgeStatus.ANONYMISING),
        (EdgeStatus.ANONYMISING, EdgeStatus.ANONYMISED),
        (EdgeStatus.ANONYMISED, EdgeStatus.FORWARDING),
        (EdgeStatus.FORWARDING, EdgeStatus.FORWARDED),
    ]:
        state.transition("sk-1", frm, to)
    return state.get("sk-1")


def _make_get(alias_id, zip_bytes):
    def _get(url, headers=None, timeout=None):
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        if url.endswith("/edge/results"):
            resp.json.return_value = {"results": [{"alias_id": alias_id, "updated_at": "2026-06-10T00:00:00Z"}]}
        else:
            resp.content = zip_bytes
        return resp
    return _get


def test_poll_reidentify_deliver_ack(env):
    master, vault, state = env
    row = _forwarded_study(state)
    alias_id = row["alias_id"]
    vault.store(alias_id, ORG, {"PatientName": "Doe^Jane", "PatientID": "MRN-1"})

    deliver = MagicMock()
    ack = MagicMock(return_value=MagicMock(raise_for_status=MagicMock()))
    poller = ResultPoller(
        state=state, vault=vault, org_id=ORG, central_url="https://c.example.com",
        edge_token="tok", deliver_fn=deliver,
        get_fn=_make_get(alias_id, _zip(_deid_dicom())), post_fn=ack,
    )
    assert poller.poll_once() == 1

    # delivered re-identified bytes carry the re-injected PHI
    delivered_files = deliver.call_args.args[0]
    assert len(delivered_files) == 1
    ds = pydicom.dcmread(io.BytesIO(delivered_files[0]))
    assert str(ds.PatientName) == "Doe^Jane"
    # acked AND advanced to delivered (ack only after delivery)
    ack.assert_called_once()
    assert state.get("sk-1")["status"] == EdgeStatus.DELIVERED


def test_missing_vault_marks_failed_no_ack(env):
    master, vault, state = env
    row = _forwarded_study(state)
    alias_id = row["alias_id"]
    # NOTE: no vault.store → lookup returns None → unrecoverable

    deliver = MagicMock()
    ack = MagicMock()
    poller = ResultPoller(
        state=state, vault=vault, org_id=ORG, central_url="https://c.example.com",
        edge_token="tok", deliver_fn=deliver,
        get_fn=_make_get(alias_id, _zip(_deid_dicom())), post_fn=ack,
    )
    assert poller.poll_once() == 0
    deliver.assert_not_called()
    ack.assert_not_called()
    assert state.get("sk-1")["status"] == EdgeStatus.FAILED


def test_delivery_failure_stays_pollable_no_ack(env):
    master, vault, state = env
    row = _forwarded_study(state)
    alias_id = row["alias_id"]
    vault.store(alias_id, ORG, {"PatientName": "Doe^Jane"})

    deliver = MagicMock(side_effect=RuntimeError("PACS unreachable"))
    ack = MagicMock()
    poller = ResultPoller(
        state=state, vault=vault, org_id=ORG, central_url="https://c.example.com",
        edge_token="tok", deliver_fn=deliver,
        get_fn=_make_get(alias_id, _zip(_deid_dicom())), post_fn=ack,
    )
    assert poller.poll_once() == 0
    ack.assert_not_called()  # never ack a result that wasn't delivered
    assert state.get("sk-1")["status"] == EdgeStatus.FORWARDED  # back to pollable
