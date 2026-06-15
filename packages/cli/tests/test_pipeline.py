"""Edge anonymisation pipeline + profile loading."""

import base64
import io

import pydicom
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, generate_uid

from radiantshield_cli import ledger, pipeline
from radiantshield_cli.config import load_config
from radiantshield_cli.profiles import Profile, load_profiles


def _dcm(study_uid, *, name="Smith^John", sex="M"):
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = CTImageStorage
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset("x", {}, file_meta=meta, preamble=b"\0" * 128)
    ds.PatientName = name
    ds.PatientID = "MRN-1"
    ds.PatientSex = sex
    ds.AccessionNumber = "ACC-1"
    ds.Modality = "CT"
    ds.StudyInstanceUID = study_uid
    ds.SeriesInstanceUID = generate_uid()
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.SOPClassUID = CTImageStorage
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def _ledger(monkeypatch):
    monkeypatch.setenv("RS_LEDGER_KEY", base64.b64encode(b"k" * 32).decode())
    return ledger.open_ledger(load_config())


# ── profiles ──────────────────────────────────────────────────────────────────

def test_load_profiles_missing_falls_back_to_strict(rs_home):
    cfg = load_config()
    ps = load_profiles(cfg.profiles_path)
    assert ps.default().name == "strict"
    assert ps.default().tag_actions == {}


def test_load_profiles_from_toml(tmp_path):
    p = tmp_path / "profiles.toml"
    p.write_text(
        'default = "ai_friendly"\n'
        "[profiles.strict]\nbase_profile = 'strict'\n"
        "[profiles.ai_friendly]\nbase_profile = 'ai_friendly'\n"
        "[profiles.ai_friendly.tag_actions]\n'00100040' = 'keep'\n",
        encoding="utf-8",
    )
    ps = load_profiles(p)
    assert ps.default_name == "ai_friendly"
    assert ps.default().base_profile == "ai_friendly"
    assert ps.default().tag_actions == {"00100040": "keep"}
    assert ps.get("strict").base_profile == "strict"


# ── pipeline ──────────────────────────────────────────────────────────────────

def test_anonymise_study_strips_phi_and_ledgers(rs_home, monkeypatch):
    led = _ledger(monkeypatch)
    suid = generate_uid()
    files = [_dcm(suid), _dcm(suid)]  # 2 instances, same study
    res = pipeline.anonymise_study(files, profile=Profile("strict", "strict"), ledger=led, org_id="demo-org")

    assert res.file_count == 2
    assert res.clean and res.phi_violations == []
    assert res.modality == "CT"
    assert res.sha256_anonymised  # manifest hash set

    # anonymised output is PHI-free: PatientName/AccessionNumber are PS3.15 Z
    # (blank) tags — present but emptied, carrying no PHI (res.clean above is the
    # authoritative gate that validate_phi_removed found nothing).
    for _name, anon in res.files:
        ds = pydicom.dcmread(io.BytesIO(anon))
        assert str(ds.PatientName) == "" and str(ds.AccessionNumber) == ""

    # PHI persisted locally under the alias and recoverable
    phi = led.lookup("demo-org", res.alias_id)
    assert phi["PatientName"] == "Smith^John"
    assert phi["PatientID"] == "MRN-1"
    assert phi["StudyInstanceUID"] == suid  # original captured for re-id


def test_anonymise_study_profile_keeps_sex(rs_home, monkeypatch):
    led = _ledger(monkeypatch)
    res = pipeline.anonymise_study(
        [_dcm(generate_uid(), sex="F")],
        profile=Profile("ai", "ai_friendly", {"00100040": "keep"}),
        ledger=led, org_id="demo-org",
    )
    ds = pydicom.dcmread(io.BytesIO(res.files[0][1]))
    assert str(ds.PatientSex) == "F"  # kept by profile


def test_each_file_gets_fresh_sop_but_shared_study_alias(rs_home, monkeypatch):
    led = _ledger(monkeypatch)
    suid = generate_uid()
    res = pipeline.anonymise_study([_dcm(suid), _dcm(suid)],
                                   profile=Profile("strict", "strict"), ledger=led, org_id="demo-org")
    study_uids = set()
    sop_uids = set()
    for _n, anon in res.files:
        ds = pydicom.dcmread(io.BytesIO(anon))
        study_uids.add(str(ds.StudyInstanceUID))
        sop_uids.add(str(ds.SOPInstanceUID))
    assert len(study_uids) == 1   # one shared alias study UID
    assert len(sop_uids) == 2     # distinct fresh SOP UIDs
    assert suid not in study_uids  # original study UID not leaked
