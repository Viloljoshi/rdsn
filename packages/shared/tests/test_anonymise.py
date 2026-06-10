"""Canonical tests for shared.anonymise (promoted from anon_engine).

The full behavioural suite also runs in services/anon_engine/tests/test_anonymise.py
via the re-export shim; this verifies the shared package directly and the core
PS3.15 invariants the edge runtime depends on.
"""

import io

import pydicom
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.tag import Tag
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from shared.anonymise import (
    _PHI_TAGS,
    _determine_compliance_codes,
    _offset_da,
    anonymise,
    extract_phi,
)

_ALIAS_PATIENT_ID = "alias-patient-abc123"


def _make_dicom_with_phi(study_uid: str | None = None) -> bytes:
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    file_meta.MediaStorageSOPInstanceUID = generate_uid()
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = file_meta.MediaStorageSOPInstanceUID
    ds.StudyInstanceUID = study_uid or generate_uid()
    ds.PatientName = "Doe^Jane"
    ds.PatientID = "MRN-12345"
    ds.PatientSex = "F"
    ds.AccessionNumber = "ACC-999"
    ds.ReferringPhysicianName = "Smith^Robert"
    ds.InstitutionName = "City General Hospital"
    ds.Modality = "MR"  # not PHI — must survive

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def _read(b: bytes):
    return pydicom.dcmread(io.BytesIO(b))


def test_strict_removes_phi_and_embeds_alias():
    raw = _make_dicom_with_phi()
    alias_study = generate_uid()
    out, phi = anonymise(raw, _ALIAS_PATIENT_ID, alias_study)
    ds = _read(out)

    # PHI tags removed
    assert "PatientName" not in ds
    assert "PatientID" not in ds
    assert "AccessionNumber" not in ds
    assert "ReferringPhysicianName" not in ds
    assert "InstitutionName" not in ds
    # Non-PHI technical tag survives
    assert ds.Modality == "MR"
    # StudyInstanceUID replaced with alias; SOPInstanceUID regenerated
    assert ds.StudyInstanceUID == alias_study
    # Alias embedded in the DICOM_PLATFORM private block (0x0009)
    block = ds.private_block(0x0009, "DICOM_PLATFORM")
    assert block[0x01].value == _ALIAS_PATIENT_ID
    # PS3.15 compliance markers
    assert ds.PatientIdentityRemoved == "YES"


def test_extract_phi_captures_identifiers():
    study_uid = generate_uid()
    raw = _make_dicom_with_phi(study_uid)
    _, phi = anonymise(raw, _ALIAS_PATIENT_ID, generate_uid())
    assert phi["PatientName"] == "Doe^Jane"
    assert phi["PatientID"] == "MRN-12345"
    assert phi["StudyInstanceUID"] == study_uid


def test_keep_profile_action_retains_tag():
    raw = _make_dicom_with_phi()
    # 0010,0040 = PatientSex; 'keep' should retain it
    out, _ = anonymise(raw, _ALIAS_PATIENT_ID, generate_uid(), profile_config={"00100040": "keep"})
    ds = _read(out)
    assert ds.PatientSex == "F"


def test_private_tags_removed_for_non_research():
    raw = _make_dicom_with_phi()
    out, _ = anonymise(raw, _ALIAS_PATIENT_ID, generate_uid())
    ds = _read(out)
    # Only our DICOM_PLATFORM alias block (0009,0010 creator + 0009,1001) may remain
    private_groups = {elem.tag.group for elem in ds if elem.tag.is_private}
    assert private_groups <= {0x0009}


def test_compliance_codes_basic_and_demographics():
    assert _determine_compliance_codes({}, None) == ["113100"]
    demo_keep = {"00101010": "keep", "00101020": "keep", "00101030": "keep", "00100040": "keep"}
    assert "113108" in _determine_compliance_codes(demo_keep, None)


def test_offset_da_shifts_date():
    assert _offset_da("20240101", 10) == "20240111"


def test_accession_number_is_a_phi_tag():
    assert Tag(0x0008, 0x0050) in _PHI_TAGS
