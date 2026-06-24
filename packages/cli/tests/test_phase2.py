"""Phase 2: ledger study-UID lookup, AI forwarder, result re-identify + return."""

import base64
import io
from pathlib import Path

from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from radiantshield_cli import dicom_send, forwarder, ledger, returner
from radiantshield_cli.config import load_config

_SR = "1.2.840.10008.5.1.4.1.1.88.11"  # Basic Text SR


def _result_bytes(study_uid, patient_name="ANON"):
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = _SR
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset("r", {}, file_meta=meta, preamble=b"\0" * 128)
    ds.SOPClassUID = _SR
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.StudyInstanceUID = study_uid
    ds.PatientName = patient_name
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def _ledger(monkeypatch):
    monkeypatch.setenv("RS_LEDGER_KEY", base64.b64encode(b"k" * 32).decode())
    return ledger.open_ledger(load_config())


# ── ledger lookup by study UID (how AI results re-link) ───────────────────────

def test_ledger_lookup_by_study_uid(rs_home, monkeypatch):
    led = _ledger(monkeypatch)
    led.store("alias-1", "demo-org", {"PatientName": "Real^Person"}, alias_study_uid="1.2.999")
    assert led.lookup_by_study_uid("demo-org", "1.2.999")["PatientName"] == "Real^Person"


def test_ledger_lookup_by_study_uid_missing(rs_home, monkeypatch):
    import pytest

    led = _ledger(monkeypatch)
    with pytest.raises(ledger.LedgerNotFound):
        led.lookup_by_study_uid("demo-org", "nope")


# ── forwarder ─────────────────────────────────────────────────────────────────

def test_forward_none_is_noop(rs_home, tmp_path):
    cfg = load_config()  # ai_transport defaults to "none"
    p = tmp_path / "a.dcm"
    p.write_bytes(b"x")
    assert forwarder.forward_to_ai(cfg, [("a.dcm", p)]) is True


def test_forward_cstore(rs_home, tmp_path, monkeypatch):
    cfg = load_config()
    cfg.ai_transport = "cstore"
    cfg.ai_dest_ae, cfg.ai_dest_host, cfg.ai_dest_port = "AI_VENDOR", "ai.local", 11115
    sent = {}

    def fake_send(datasets, **kw):
        sent["n"] = len(datasets)
        sent["ae"] = kw["called_ae"]
        return dicom_send.SendResult(ok=True, files_sent=len(datasets), files_total=len(datasets))

    monkeypatch.setattr(forwarder.dicom_send, "send_datasets", fake_send)
    p = tmp_path / "a.dcm"
    p.write_bytes(_result_bytes(generate_uid()))
    assert forwarder.forward_to_ai(cfg, [("a.dcm", p)]) is True
    assert sent["ae"] == "AI_VENDOR" and sent["n"] == 1


def test_forward_cstore_missing_config_fails(rs_home, tmp_path):
    cfg = load_config()
    cfg.ai_transport = "cstore"  # no ae/host/port
    p = tmp_path / "a.dcm"
    p.write_bytes(_result_bytes(generate_uid()))
    assert forwarder.forward_to_ai(cfg, [("a.dcm", p)]) is False


# ── returner (re-identify + return to PACS) ───────────────────────────────────

def test_reidentify_and_return(rs_home, monkeypatch):
    led = _ledger(monkeypatch)
    suid = generate_uid()
    led.store("alias-1", "demo-org", {"PatientName": "Smith^John", "PatientID": "MRN-1"},
              alias_study_uid=suid)
    cfg = load_config()
    cfg.pacs_host, cfg.pacs_port, cfg.pacs_ae = "10.0.0.5", 11113, "HOROS"

    captured = {}

    def fake_send(datasets, **kw):
        captured["names"] = [str(d.PatientName) for d in datasets]
        captured["ae"] = kw["called_ae"]
        return dicom_send.SendResult(ok=True, files_sent=len(datasets), files_total=len(datasets))

    monkeypatch.setattr(returner.dicom_send, "send_datasets", fake_send)
    delivered, failed = returner.reidentify_and_return(cfg, led, [_result_bytes(suid)])
    assert delivered == 1 and failed == 0
    assert captured["ae"] == "HOROS"
    assert captured["names"] == ["Smith^John"]  # PHI re-injected before send


def test_reidentify_unknown_study_fails(rs_home, monkeypatch):
    led = _ledger(monkeypatch)
    cfg = load_config()
    cfg.pacs_host, cfg.pacs_port, cfg.pacs_ae = "h", 1, "PACS"
    monkeypatch.setattr(returner.dicom_send, "send_datasets",
                        lambda d, **k: dicom_send.SendResult(ok=True, files_sent=len(d), files_total=len(d)))
    delivered, failed = returner.reidentify_and_return(cfg, led, [_result_bytes(generate_uid())])
    assert delivered == 0 and failed == 1  # no ledger entry → cannot re-identify


def test_return_requires_pacs_config(rs_home, monkeypatch):
    led = _ledger(monkeypatch)
    cfg = load_config()  # no PACS configured
    delivered, failed = returner.reidentify_and_return(cfg, led, [_result_bytes(generate_uid())])
    assert delivered == 0 and failed == 1
