"""Full PS3.15 Table E.1-1 behaviour: action-accurate X/Z/D/U dispatch, retain
options via profile override, and present-only PHI extraction."""

import io

import pydicom
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.tag import Tag
from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, generate_uid

from radiantshield_anonymiser import anonymise, extract_phi, validate_phi_removed
from radiantshield_anonymiser.tags import _PHI_TAGS, ps315_action_for

_ALIAS_PT = "alias-pt"
_ALIAS_STUDY = generate_uid()


def _bytes(**over):
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = CTImageStorage
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset("x", {}, file_meta=meta, preamble=b"\0" * 128)
    ds.PatientName = over.get("patient_name", "Smith^John")
    ds.PatientID = over.get("patient_id", "MRN-1")
    ds.AccessionNumber = over.get("accession", "ACC-1")
    ds.PatientSex = over.get("patient_sex", "M")
    ds.PatientAge = over.get("patient_age", "045Y")
    ds.StudyInstanceUID = over.get("study_uid", generate_uid())
    ds.SeriesInstanceUID = generate_uid()
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.SOPClassUID = CTImageStorage
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


# ── table shape ───────────────────────────────────────────────────────────────

def test_full_table_loaded():
    # The expanded PS3.15 baseline is an order of magnitude bigger than the old 39.
    assert len(_PHI_TAGS) > 500
    # Spot-check representative actions.
    assert ps315_action_for(Tag(0x0010, 0x0010)) == "blank"     # PatientName  (Z)
    assert ps315_action_for(Tag(0x0008, 0x0050)) == "blank"     # AccessionNumber (Z)
    assert ps315_action_for(Tag(0x0008, 0x0018)) == "remap_uid"  # SOPInstanceUID (U)
    assert ps315_action_for(Tag(0x0008, 0x0090)) == "blank"     # ReferringPhysicianName (Z, Type-2)
    assert ps315_action_for(Tag(0x0008, 0x1070)) == "remove"    # OperatorsName (X)


def test_repeating_group_ranges_match():
    # 50xx Curve Data and 60xx Overlay families are matched by range, not listed.
    assert ps315_action_for(Tag(0x5000, 0x0000)) == "remove"
    assert ps315_action_for(Tag(0x6000, 0x3000)) == "remove"
    # A genuinely non-PHI technical tag is not governed.
    assert ps315_action_for(Tag(0x7FE0, 0x0010)) is None  # PixelData


# ── action dispatch ───────────────────────────────────────────────────────────

def test_z_action_blanks_not_deletes():
    anon, _ = anonymise(_bytes(), _ALIAS_PT, _ALIAS_STUDY)
    ds = pydicom.dcmread(io.BytesIO(anon))
    # Z tags remain present but empty.
    assert "PatientName" in ds and str(ds.PatientName) == ""
    assert "AccessionNumber" in ds and str(ds.AccessionNumber) == ""


def test_u_action_remaps_uid_present_and_changed():
    orig_uid = generate_uid()
    anon, phi = anonymise(_bytes(study_uid=orig_uid), _ALIAS_PT, _ALIAS_STUDY)
    ds = pydicom.dcmread(io.BytesIO(anon))
    # SOPInstanceUID present, regenerated (not the original, not empty).
    assert "SOPInstanceUID" in ds
    assert str(ds.SOPInstanceUID) not in ("", phi.get("SOPInstanceUID", ""))


def test_x_action_removes_entirely():
    # OperatorsName (0008,1070) is X — deleted, not blanked.
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = CTImageStorage
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset("x", {}, file_meta=meta, preamble=b"\0" * 128)
    ds.PatientName = "A^B"
    ds.OperatorsName = "Tech^Op"
    ds.StudyInstanceUID = generate_uid()
    ds.SeriesInstanceUID = generate_uid()
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.SOPClassUID = CTImageStorage
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    anon, _ = anonymise(buf.getvalue(), _ALIAS_PT, _ALIAS_STUDY)
    out = pydicom.dcmread(io.BytesIO(anon))
    assert "OperatorsName" not in out  # X = removed


# ── profile override beats the baseline ───────────────────────────────────────

def test_profile_override_keeps_a_baseline_blanked_tag():
    # AI-Friendly: keep PatientSex (00100040) though PS3.15 baseline would clear it.
    anon, _ = anonymise(_bytes(patient_sex="F"), _ALIAS_PT, _ALIAS_STUDY,
                        profile_config={"00100040": "keep"})
    ds = pydicom.dcmread(io.BytesIO(anon))
    assert str(ds.PatientSex) == "F"  # override wins


def test_profile_override_can_force_remove():
    # Override a Z (blank) tag to full remove.
    anon, _ = anonymise(_bytes(), _ALIAS_PT, _ALIAS_STUDY,
                        profile_config={"00100010": "remove"})
    ds = pydicom.dcmread(io.BytesIO(anon))
    assert "PatientName" not in ds  # forced X via profile


# ── present-only extraction ───────────────────────────────────────────────────

def test_extract_phi_omits_absent_and_empty_tags():
    # A study with only a few identifiers should not yield hundreds of keys.
    anon_input = _bytes(patient_name="Doe^J", patient_id="MRN-9", accession="")
    ds = pydicom.dcmread(io.BytesIO(anon_input))
    phi = extract_phi(ds)
    assert phi["PatientName"] == "Doe^J"
    assert phi["PatientID"] == "MRN-9"
    # AccessionNumber was empty in the source → not captured.
    assert "AccessionNumber" not in phi
    # A tag never present is absent too.
    assert "ReferringPhysicianName" not in phi
    # Sanity: the dict is small (only what the study actually carried), not ~600.
    assert len(phi) < 20


def test_output_is_ps315_clean():
    anon, _ = anonymise(_bytes(), _ALIAS_PT, _ALIAS_STUDY)
    assert validate_phi_removed(anon) == []
