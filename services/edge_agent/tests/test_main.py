"""Tests for edge_agent.main — enroll, component wiring, control handler, socket."""

import json
import os
import socket
import threading
import time
from unittest.mock import MagicMock

import pydicom
import pytest
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from edge_agent import keymgr, main
from edge_agent.settings import EdgeSettings
from edge_agent.state import EdgeStatus


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _settings(tmp_path, **over):
    base = dict(
        central_url="https://c.example.com",
        org_id="demo-org",
        enroll_secret="enroll-me",
        vault_db_path=str(tmp_path / "vault.db"),
        state_db_path=str(tmp_path / "state.db"),
        staging_dir=str(tmp_path / "staging"),
        control_socket_path=str(tmp_path / "edge.sock"),
    )
    base.update(over)
    return EdgeSettings(**base)


def _write_dicom(path, study_uid):
    fm = FileMetaDataset()
    fm.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    fm.MediaStorageSOPInstanceUID = generate_uid()
    fm.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(None, {}, file_meta=fm, preamble=b"\x00" * 128)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = fm.MediaStorageSOPInstanceUID
    ds.StudyInstanceUID = study_uid
    ds.PatientName = "Doe^Jane"
    ds.Modality = "MR"
    ds.save_as(path, enforce_file_format=True)


def test_do_enroll_generates_key_and_persists_token(tmp_path):
    settings = _settings(tmp_path)
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    resp.json.return_value = {"edge_id": "e123", "org_id": "demo-org", "edge_token": "TOK"}
    post = MagicMock(return_value=resp)

    res = main.do_enroll(settings, post_fn=post)
    assert res["edge_id"] == "e123"
    # master key generated + persisted with 0600, never sent to central
    assert os.path.exists(res["key_path"])
    assert oct(os.stat(res["key_path"]).st_mode)[-3:] == "600"
    sent = post.call_args.kwargs["json"]
    assert "edge_token" not in sent and "master" not in json.dumps(sent).lower()
    # enrollment persisted with the token
    enr = main.load_enrollment(settings)
    assert enr["edge_token"] == "TOK" and enr["edge_id"] == "e123"


def test_do_enroll_preserves_existing_key_on_reenroll(tmp_path):
    """Re-enrolling must NOT overwrite an existing vault key (would orphan all PHI)."""
    settings = _settings(tmp_path, edge_key_path=str(tmp_path / "edge.key"))
    keymgr.save_master_key(settings.edge_key_path, keymgr.generate_master_key())
    with open(settings.edge_key_path, "rb") as fh:
        original = fh.read()
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    resp.json.return_value = {"edge_id": "e2", "org_id": "demo-org", "edge_token": "T2"}

    main.do_enroll(settings, post_fn=MagicMock(return_value=resp))  # must not raise

    with open(settings.edge_key_path, "rb") as fh:
        assert fh.read() == original  # key untouched
    assert main.load_enrollment(settings)["edge_token"] == "T2"  # token refreshed


def _enroll_locally(settings):
    """Enroll without network by writing the key + enrollment file directly."""
    key_path = str(os.path.dirname(settings.vault_db_path) + "/edge_master.key")
    keymgr.save_master_key(key_path, keymgr.generate_master_key())
    with open(main._enrollment_path(settings), "w") as fh:
        json.dump({"edge_id": "e1", "org_id": "demo-org", "edge_token": "TOK", "key_path": key_path}, fh)


def test_control_handler_ingest_and_status(tmp_path):
    settings = _settings(tmp_path)
    _enroll_locally(settings)
    components = main.build_components(settings)
    handler = main.ControlHandler(components)

    indir = tmp_path / "in"
    indir.mkdir()
    _write_dicom(str(indir / "a.dcm"), generate_uid())

    resp = handler.handle({"cmd": "ingest", "folder": str(indir), "recursive": True})
    assert resp["ok"] and resp["summary"]["studies_ingested"] == 1

    st = handler.handle({"cmd": "status"})
    assert st["ok"]
    assert st["counts"][EdgeStatus.ANONYMISED] == 1


def test_control_handler_unknown_command(tmp_path):
    settings = _settings(tmp_path)
    _enroll_locally(settings)
    handler = main.ControlHandler(main.build_components(settings))
    resp = handler.handle({"cmd": "frobnicate"})
    assert resp["ok"] is False


def test_control_socket_roundtrip(tmp_path):
    """The CLI talks to the daemon's control socket; status returns counts."""
    settings = _settings(tmp_path)
    _enroll_locally(settings)
    handler = main.ControlHandler(main.build_components(settings))
    stop = threading.Event()
    t = threading.Thread(target=main._serve_control,
                         args=(handler, settings.control_socket_path, stop), daemon=True)
    t.start()
    try:
        # wait for the socket to come up
        for _ in range(50):
            if os.path.exists(settings.control_socket_path):
                break
            time.sleep(0.02)
        from edge_agent.cli import _send
        resp = _send(settings.control_socket_path, {"cmd": "status"})
        assert resp["ok"] and EdgeStatus.PENDING in resp["counts"]
    finally:
        stop.set()
        t.join(timeout=3)


def test_build_components_requires_enrollment(tmp_path):
    settings = _settings(tmp_path)
    with pytest.raises(RuntimeError, match="not enrolled"):
        main.build_components(settings)


# ── Inbound C-STORE SCP wiring (Unit 4) ──────────────────────────────────────

def _scp_settings(tmp_path, **over):
    base = dict(
        scp_enabled=True, scp_bind_host="127.0.0.1",
        allowed_calling_aes=["TESTSCU"], scp_incoming_dir=str(tmp_path / "incoming"),
        scp_idle_threshold_seconds=0,
    )
    base.update(over)
    return _settings(tmp_path, **base)


def test_build_components_wires_scp_when_enabled(tmp_path):
    settings = _scp_settings(tmp_path)
    _enroll_locally(settings)
    assert main.build_components(settings).scp is not None


def test_build_components_no_scp_when_disabled(tmp_path):
    settings = _settings(tmp_path)
    _enroll_locally(settings)
    assert main.build_components(settings).scp is None


def test_status_includes_scp_stats_when_enabled(tmp_path):
    settings = _scp_settings(tmp_path)
    _enroll_locally(settings)
    handler = main.ControlHandler(main.build_components(settings))
    resp = handler.handle({"cmd": "status"})
    assert resp["ok"] and resp["scp"]["receiving"] == 0
    assert resp["scp"]["late_after_flush"] == 0


def test_scp_end_to_end_cstore(tmp_path):
    """Bind a real port, C-STORE one study from an allowlisted AE, reach ANONYMISED.

    Skipped if the test host can't bind a DICOM listener (e.g. restricted CI).
    """
    from pynetdicom import AE as _AE

    port = _free_port()
    settings = _scp_settings(tmp_path, scp_port=port)
    _enroll_locally(settings)
    components = main.build_components(settings)
    try:
        components.scp.start()
    except OSError as exc:
        pytest.skip(f"cannot bind SCP port in this environment: {exc}")

    try:
        study_uid = generate_uid()
        send_path = tmp_path / "send.dcm"
        _write_dicom(str(send_path), study_uid)
        ds = pydicom.dcmread(str(send_path))

        ae = _AE(ae_title="TESTSCU")
        ae.add_requested_context(ds.SOPClassUID, ds.file_meta.TransferSyntaxUID)
        assoc = ae.associate("127.0.0.1", port)
        assert assoc.is_established
        status = assoc.send_c_store(ds)
        assert status and status.Status == 0x0000
        assoc.release()

        components.scp.sweep()  # idle threshold 0 → immediately claimable
        master = components.ingestor._master
        study_key = keymgr.hmac_study_key(master, study_uid)
        row = components.state.get(study_key)
        assert row is not None and row["status"] == EdgeStatus.ANONYMISED
    finally:
        components.scp.shutdown()
