"""Anonymiser library: anonymise, extract, validate, crypto, manifest, tag unity."""

import io

import pydicom
import pytest
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.tag import Tag
from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, generate_uid

from radiantshield_anonymiser import (
    anonymise,
    assess_phi_tags,
    compute_manifest_hash,
    decrypt_phi,
    encrypt_phi,
    extract_phi,
    reidentify_dicom,
    validate_phi_removed,
)
from radiantshield_anonymiser.tags import _PHI_TAGS, _PS315_REMOVE_TAGS

_ALIAS_PATIENT = "alias-patient-abc123"
_ALIAS_STUDY = generate_uid()


def _dicom_bytes(*, patient_name="Smith^John", patient_id="MRN-12345",
                 accession="ACC-2024-0001", patient_sex="M", study_desc="Brain MRI",
                 study_uid=None):
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = CTImageStorage
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset("x.dcm", {}, file_meta=meta, preamble=b"\0" * 128)
    ds.PatientName = patient_name
    ds.PatientID = patient_id
    ds.AccessionNumber = accession
    ds.PatientSex = patient_sex
    ds.StudyDescription = study_desc
    ds.StudyDate = "20240115"
    ds.StudyInstanceUID = study_uid or generate_uid()
    ds.SeriesInstanceUID = generate_uid()
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.SOPClassUID = CTImageStorage
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


# ── tag-set unification invariant ─────────────────────────────────────────────

def test_phi_tags_derived_from_remove_tags():
    # The anonymisation set IS the validation set — one source, no drift.
    assert _PHI_TAGS == frozenset(_PS315_REMOVE_TAGS)
    assert Tag(0x0008, 0x0050) in _PHI_TAGS  # AccessionNumber present


# ── anonymise ─────────────────────────────────────────────────────────────────

def test_anonymise_strips_phi_and_returns_clean():
    orig = _dicom_bytes()
    anon, phi = anonymise(orig, _ALIAS_PATIENT, _ALIAS_STUDY)
    ds = pydicom.dcmread(io.BytesIO(anon))
    # PS3.15 Z action: PatientName/ID/AccessionNumber are blanked (present-but-empty),
    # not deleted — downstream systems expecting the element still find it, empty.
    assert str(ds.PatientName) == ""
    assert str(ds.PatientID) == ""
    assert str(ds.AccessionNumber) == ""
    # StudyInstanceUID replaced with alias (not deleted)
    assert str(ds.StudyInstanceUID) == _ALIAS_STUDY
    # SOPInstanceUID regenerated (differs from original)
    assert str(ds.SOPInstanceUID) != phi.get("SOPInstanceUID")
    # compliance tags set
    assert ds.PatientIdentityRemoved == "YES"
    assert validate_phi_removed(anon) == []  # PS3.15 clean (blanked == clean)


def test_anonymise_extracts_phi_before_stripping():
    orig = _dicom_bytes(patient_name="Doe^Jane", patient_id="MRN-999")
    _anon, phi = anonymise(orig, _ALIAS_PATIENT, _ALIAS_STUDY)
    assert phi["PatientName"] == "Doe^Jane"
    assert phi["PatientID"] == "MRN-999"
    assert "StudyInstanceUID" in phi  # captured for re-identification


def test_anonymise_embeds_alias_in_private_block():
    anon, _ = anonymise(_dicom_bytes(), _ALIAS_PATIENT, _ALIAS_STUDY)
    ds = pydicom.dcmread(io.BytesIO(anon))
    block = ds.private_block(0x0009, "DICOM_PLATFORM")
    assert str(block[0x01].value) == _ALIAS_PATIENT


def test_profile_keep_action_retains_tag():
    # AI-friendly style: keep PatientSex (00100040)
    orig = _dicom_bytes(patient_sex="F")
    anon, _ = anonymise(orig, _ALIAS_PATIENT, _ALIAS_STUDY,
                        profile_config={"00100040": "keep"})
    ds = pydicom.dcmread(io.BytesIO(anon))
    assert str(ds.PatientSex) == "F"  # kept


def test_strict_default_clears_everything():
    # No profile = strict PS3.15 baseline. PatientSex is a Z (blank) tag, so it's
    # cleared to empty rather than deleted; either way it holds no PHI.
    orig = _dicom_bytes(patient_sex="M")
    anon, _ = anonymise(orig, _ALIAS_PATIENT, _ALIAS_STUDY)
    ds = pydicom.dcmread(io.BytesIO(anon))
    assert str(ds.PatientSex) == ""  # blanked, not the original "M"
    assert validate_phi_removed(anon) == []  # PS3.15 clean


# ── extract_phi ───────────────────────────────────────────────────────────────

def test_extract_phi_omits_absent_tags():
    ds = pydicom.dcmread(io.BytesIO(_dicom_bytes(accession="")))
    phi = extract_phi(ds)
    assert "PatientName" in phi


# ── validation ────────────────────────────────────────────────────────────────

def test_validate_flags_remaining_phi():
    # original (un-anonymised) bytes have PHI → violations
    violations = validate_phi_removed(_dicom_bytes())
    assert "PatientName" in violations and "PatientID" in violations


def test_assess_strict_vs_nonstrict():
    raw = _dicom_bytes(patient_name="Real^Person")
    assert "PatientName" in assess_phi_tags(raw, strict=True).violations
    # non-strict: a real value is still a violation
    assert "PatientName" in assess_phi_tags(raw, strict=False).violations


def test_assess_dummy_value_is_warning_not_violation():
    raw = _dicom_bytes(patient_name="ANONYMOUS^ANONYMOUS")
    res = assess_phi_tags(raw, strict=False)
    assert "PatientName" in res.warnings
    assert "PatientName" not in res.violations


# ── crypto ────────────────────────────────────────────────────────────────────

def test_crypto_round_trip():
    key = b"0" * 32
    ct, nonce = encrypt_phi(b"secret-phi", key)
    assert decrypt_phi(ct, nonce, key) == b"secret-phi"


def test_crypto_tamper_raises():
    from cryptography.exceptions import InvalidTag
    key = b"0" * 32
    ct, nonce = encrypt_phi(b"x", key)
    with pytest.raises(InvalidTag):
        decrypt_phi(ct + b"\x00", nonce, key)


def test_crypto_rejects_short_key():
    with pytest.raises(ValueError):
        encrypt_phi(b"x", b"short")


# ── manifest ──────────────────────────────────────────────────────────────────

def test_manifest_hash_is_order_independent():
    a = compute_manifest_hash([("uid2", "hashB"), ("uid1", "hashA")])
    b = compute_manifest_hash([("uid1", "hashA"), ("uid2", "hashB")])
    assert a == b


# ── reidentify (round-trip) ───────────────────────────────────────────────────

def test_reidentify_restores_phi():
    orig = _dicom_bytes(patient_name="Doe^Jane", patient_id="MRN-777")
    anon, phi = anonymise(orig, _ALIAS_PATIENT, _ALIAS_STUDY)
    # the AI result, for testing, is the anonymised file itself
    reid = reidentify_dicom(anon, phi)
    ds = pydicom.dcmread(io.BytesIO(reid))
    assert str(ds.PatientName) == "Doe^Jane"
    assert str(ds.PatientID) == "MRN-777"


def test_reidentify_skips_none_values():
    anon, _ = anonymise(_dicom_bytes(), _ALIAS_PATIENT, _ALIAS_STUDY)
    reid = reidentify_dicom(anon, {"PatientName": "X^Y", "PatientID": None})
    ds = pydicom.dcmread(io.BytesIO(reid))
    assert str(ds.PatientName) == "X^Y"
    # PatientID is blanked (Z) by anonymise; a None re-id value is skipped, so it
    # stays empty rather than being written as the literal "None".
    assert str(ds.PatientID) == ""


def test_reidentify_preserves_result_identity_uids():
    """An AI result (SR) is a NEW object — reidentify must NOT overwrite its own
    SOPInstanceUID/SeriesInstanceUID/SOPClassUID/Modality with the source study's
    values, or the PACS drops it as a duplicate of the original instance. But it
    MUST re-inject StudyInstanceUID (to attach the result to the original study)
    and the patient PHI. Regression test for the AI round-trip 'instance already
    stored' bug.
    """
    from pydicom.uid import BasicTextSRStorage, generate_uid

    # A result SR with its OWN fresh identity (as the AI vendor produces).
    sr_sop, sr_series, anon_study = generate_uid(), generate_uid(), generate_uid()
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = BasicTextSRStorage
    meta.MediaStorageSOPInstanceUID = sr_sop
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    sr = FileDataset(None, {}, file_meta=meta, preamble=b"\x00" * 128)
    sr.SOPClassUID = BasicTextSRStorage
    sr.SOPInstanceUID = sr_sop
    sr.SeriesInstanceUID = sr_series
    sr.StudyInstanceUID = anon_study
    sr.Modality = "SR"
    buf = io.BytesIO()
    sr.save_as(buf, enforce_file_format=True)

    # Ledger PHI map captures the original instance's UIDs (they're in _PHI_TAGS).
    orig_ct_sop, orig_ct_series = generate_uid(), generate_uid()
    phi = {
        "PatientName": "Doe^Jane",
        "PatientID": "MRN-1",
        "StudyInstanceUID": "1.2.840.113619.2.55.3.99",  # original study
        "SOPInstanceUID": orig_ct_sop,        # original CT instance — must NOT clobber the SR
        "SeriesInstanceUID": orig_ct_series,  # original CT series — must NOT clobber the SR
        "Modality": "CT",
        "SOPClassUID": "1.2.840.10008.5.1.4.1.1.2",  # CT Image Storage
    }

    out = pydicom.dcmread(io.BytesIO(reidentify_dicom(buf.getvalue(), phi)))
    # The SR keeps its OWN identity (no collision with the source instance).
    assert str(out.SOPInstanceUID) == sr_sop
    assert str(out.SeriesInstanceUID) == sr_series
    assert str(out.SOPClassUID) == BasicTextSRStorage
    assert str(out.Modality) == "SR"
    # StudyInstanceUID IS re-attached to the original study, and PHI re-injected.
    assert str(out.StudyInstanceUID) == "1.2.840.113619.2.55.3.99"
    assert str(out.PatientName) == "Doe^Jane"
