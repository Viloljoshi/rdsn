"""Tests for the DICOM anonymisation function.

Written test-first (Execution note from plan). Uses synthetic pydicom Datasets
rather than real DICOM files — no binary fixture dependencies.

Tests verify:
  - All _PHI_TAGS (including AccessionNumber) are absent after Strict anonymise()
  - Private tags are removed (remove_private_tags())
  - StudyInstanceUID is replaced with the alias value
  - PHI dict is extracted before stripping (including StudyInstanceUID capture)
  - Missing PHI tags do not cause errors
  - Tags inside sequences are removed (ds.walk() recursion)
  - alias_id is stored in a private DICOM_PLATFORM block
  - PS3.15 compliance tags (0012,0062) and (0012,0064) are set
  - Profile 'keep' action retains demographic tags (AI-Friendly)
  - Profile 'offset' action shifts date tags by the configured days
  - Profile 'replace' action substitutes a VR-appropriate dummy
  - Research profile retains safe private tags (skips remove_private_tags)
  - Empty / None profile_config behaves as Strict
  - AccessionNumber is absent from Strict-anonymized output (regression)
"""

import io

import pydicom
import pytest
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.sequence import Sequence
from pydicom.tag import Tag
from pydicom.uid import ExplicitVRLittleEndian, generate_uid

from anon_engine.anonymise import (
    _PHI_TAGS,
    _determine_compliance_codes,
    _offset_da,
    _offset_dt,
    anonymise,
    extract_phi,
)


def _phi_cleared(ds, tag) -> bool:
    """PS3.15-compliant outcome for a PHI tag: removed (X), present-but-emptied
    (Z/blank), dummied (D), or — for UID tags (U) — present-but-remapped. Under
    the full Table E.1-1 baseline many identity tags are blanked rather than
    deleted, and UIDs are remapped, so 'absent' is no longer the only result."""
    from radiantshield_anonymiser.tags import ps315_action_for

    if tag not in ds:
        return True
    # remap_uid (U) tags are structurally required and replaced with a fresh UID —
    # a present, remapped UID is compliant.
    if ps315_action_for(tag) == "remap_uid":
        return True
    value = ds[tag].value
    if value is None:
        return True
    try:
        if len(value) == 0:  # empty str / sequence / bytes
            return True
    except TypeError:
        pass
    return str(value).strip() == ""

# ── Helpers ──────────────────────────────────────────────────────────────────

_STUDY_UID = generate_uid()
_ALIAS_PATIENT_ID = "alias-patient-abc123"
_ALIAS_STUDY_UID = generate_uid()


def _make_dicom_bytes(
    patient_name: str = "Smith^John",
    patient_id: str = "MRN-12345",
    study_uid: str | None = None,
    accession_number: str | None = "ACC-2024-0001",
    patient_age: str | None = "044Y",
    patient_sex: str | None = "M",
    patient_size: str | None = None,  # not set by default (numeric DS type)
    patient_weight: str | None = None,
    study_date: str | None = "20240101",
    study_time: str | None = "120000.000000",
    include_sequence_with_phi: bool = False,
    include_existing_private: bool = False,
) -> bytes:
    """Build minimal DICOM Part 10 bytes with configurable PHI tags."""
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"  # CT Image Storage
    sop_uid = generate_uid()
    file_meta.MediaStorageSOPInstanceUID = sop_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)

    # Mandatory structural tags
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = sop_uid
    ds.StudyInstanceUID = study_uid or _STUDY_UID
    ds.SeriesInstanceUID = generate_uid()
    if study_date:
        ds.StudyDate = study_date
    if study_time:
        ds.StudyTime = study_time

    # PHI tags
    ds.PatientName = patient_name
    ds.PatientID = patient_id
    ds.PatientBirthDate = "19800101"
    if patient_sex:
        ds.PatientSex = patient_sex
    if patient_age:
        ds.PatientAge = patient_age
    if patient_size is not None:
        ds.PatientSize = patient_size
    if patient_weight is not None:
        ds.PatientWeight = patient_weight
    ds.ReferringPhysicianName = "Jones^Mary"
    ds.InstitutionName = "General Hospital"
    ds.InstitutionAddress = "123 Main St"
    ds.InstitutionalDepartmentName = "Radiology"
    ds.OperatorsName = "Operator^Name"
    ds.PhysiciansOfRecord = "Physician^Name"
    ds.PerformingPhysicianName = "Performer^Name"
    ds.DerivationDescription = "original"
    ds.AdmittingDiagnosesDescription = "Some diagnosis"
    ds.StudyDescription = "Chest CT"
    ds.SeriesDescription = "Axial"

    if accession_number:
        ds.AccessionNumber = accession_number

    if include_sequence_with_phi:
        seq_item = Dataset()
        seq_item.PatientName = "PHI_Inside_Sequence"
        seq_item.ScheduledPerformingPhysicianName = "SchedPhysician^Name"
        ds.RequestAttributesSequence = Sequence([seq_item])

    if include_existing_private:
        ds.add_new([0x0009, 0x0011], "LO", "ExistingPrivateValue")

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


# ── Core PHI removal ──────────────────────────────────────────────────────────


def test_patient_name_cleared_after_anonymise():
    """PatientName tag (0010,0010) is cleared (Z=blanked) by anonymise()."""
    raw = _make_dicom_bytes()
    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    assert _phi_cleared(ds, Tag(0x0010, 0x0010)), "PatientName still holds PHI"


def test_patient_id_cleared_after_anonymise():
    """PatientID tag (0010,0020) is cleared (Z=blanked) by anonymise()."""
    raw = _make_dicom_bytes()
    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    assert _phi_cleared(ds, Tag(0x0010, 0x0020)), "PatientID still holds PHI"


def test_patient_birth_date_cleared_after_anonymise():
    """PatientBirthDate tag (0010,0030) is cleared by anonymise()."""
    raw = _make_dicom_bytes()
    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    assert _phi_cleared(ds, Tag(0x0010, 0x0030)), "PatientBirthDate still holds PHI"


def test_all_phi_tags_cleared_after_anonymise():
    """Every tag in _PHI_TAGS is cleared (removed or blanked) in the output."""
    raw = _make_dicom_bytes()
    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    for tag in _PHI_TAGS:
        assert _phi_cleared(ds, tag), f"PHI tag {tag} still holds a value after anonymise()"


def test_accession_number_cleared_after_strict_anonymise():
    """AccessionNumber (0008,0050) is cleared — regression for previously leaked tag."""
    raw = _make_dicom_bytes(accession_number="ACC-REGRESSION-001")
    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    assert _phi_cleared(ds, Tag(0x0008, 0x0050)), "AccessionNumber still holds PHI"


def test_private_tags_removed_after_anonymise():
    """All odd-group (private) tags from the original file are removed."""
    raw = _make_dicom_bytes(include_existing_private=True)
    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    # All private groups are odd-numbered (0009, 000B, ..., FFFD)
    non_platform_private = [
        elem for elem in ds
        if elem.tag.group % 2 == 1 and elem.tag.group != 0x0009
    ]
    assert len(non_platform_private) == 0, (
        f"Original private tags not removed: {non_platform_private}"
    )
    # Also verify original private data (0009,0011) is gone
    assert pydicom.tag.Tag(0x0009, 0x0011) not in ds


# ── UID replacement ───────────────────────────────────────────────────────────


def test_study_instance_uid_replaced_with_alias():
    """StudyInstanceUID in the anonymised file equals alias_study_uid."""
    original_uid = generate_uid()
    raw = _make_dicom_bytes(study_uid=original_uid)

    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    assert str(ds.StudyInstanceUID) == _ALIAS_STUDY_UID
    assert str(ds.StudyInstanceUID) != original_uid


# ── PHI extraction ────────────────────────────────────────────────────────────


def test_phi_dict_returned_by_anonymise():
    """anonymise() returns (bytes, phi_dict) where phi_dict contains extracted PHI."""
    raw = _make_dicom_bytes(patient_name="Doe^Jane", patient_id="MRN-99999")

    _, phi_dict = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    assert isinstance(phi_dict, dict)
    assert phi_dict.get("PatientName") == "Doe^Jane"
    assert phi_dict.get("PatientID") == "MRN-99999"
    assert phi_dict.get("PatientBirthDate") == "19800101"


def test_accession_number_captured_in_phi_dict():
    """AccessionNumber is in the PHI dict so re-identification can restore it."""
    raw = _make_dicom_bytes(accession_number="ACC-2024-RTEST")

    _, phi_dict = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    assert phi_dict.get("AccessionNumber") == "ACC-2024-RTEST"


def test_study_instance_uid_captured_in_phi_dict():
    """Original StudyInstanceUID is captured before replacement for re-identification."""
    original_uid = generate_uid()
    raw = _make_dicom_bytes(study_uid=original_uid)

    _, phi_dict = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    assert phi_dict.get("StudyInstanceUID") == original_uid


def test_extract_phi_returns_present_tags():
    """extract_phi() returns a dict of present PHI tag values."""
    raw = _make_dicom_bytes(patient_name="Test^Patient", patient_id="MRN-001")
    ds = pydicom.dcmread(io.BytesIO(raw))

    phi = extract_phi(ds)

    assert phi["PatientName"] == "Test^Patient"
    assert phi["PatientID"] == "MRN-001"
    assert phi["PatientBirthDate"] == "19800101"


def test_extract_phi_captures_study_instance_uid():
    """extract_phi() captures StudyInstanceUID even though it is not in _PHI_TAGS."""
    original_uid = generate_uid()
    raw = _make_dicom_bytes(study_uid=original_uid)
    ds = pydicom.dcmread(io.BytesIO(raw))

    phi = extract_phi(ds)

    assert phi["StudyInstanceUID"] == original_uid


# ── Edge cases ────────────────────────────────────────────────────────────────


def test_missing_phi_tag_no_error():
    """anonymise() handles DICOM files missing optional PHI tags without KeyError."""
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    sop_uid = generate_uid()
    file_meta.MediaStorageSOPInstanceUID = sop_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian

    ds = FileDataset(None, {}, file_meta=file_meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = "1.2.840.10008.5.1.4.1.1.2"
    ds.SOPInstanceUID = sop_uid
    ds.StudyInstanceUID = generate_uid()
    ds.SeriesInstanceUID = generate_uid()
    # PatientName, PatientBirthDate, etc. intentionally absent

    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    raw = buf.getvalue()

    result_bytes, phi_dict = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    assert result_bytes is not None
    assert isinstance(phi_dict, dict)


def test_phi_tags_in_sequences_removed():
    """PHI nested inside a sequence is eliminated. Under the full PS3.15 table,
    RequestAttributesSequence (0040,0275) itself carries the X (remove) action, so
    the whole sequence — and any PHI within it — is deleted. If a sequence the
    standard keeps is present, its inner PHI must still be cleared by walk()."""
    raw = _make_dicom_bytes(include_sequence_with_phi=True)

    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    if hasattr(ds, "RequestAttributesSequence"):
        for seq_item in ds.RequestAttributesSequence:
            assert _phi_cleared(seq_item, Tag(0x0010, 0x0010)), (
                "PatientName (0010,0010) still holds PHI inside sequence item"
            )
    # Otherwise the sequence was removed entirely (PS3.15 X action) — also clean.


def test_empty_profile_config_behaves_as_strict():
    """Empty profile_config {} clears all _PHI_TAGS — same as no profile."""
    raw = _make_dicom_bytes(accession_number="ACC-EMPTY-PROFILE")
    result_bytes_none, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID, profile_config=None)
    result_bytes_empty, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID, profile_config={})

    ds_none = pydicom.dcmread(io.BytesIO(result_bytes_none))
    ds_empty = pydicom.dcmread(io.BytesIO(result_bytes_empty))

    for tag in _PHI_TAGS:
        assert _phi_cleared(ds_none, tag), f"Tag {tag} holds a value in none-profile output"
        assert _phi_cleared(ds_empty, tag), f"Tag {tag} holds a value in empty-profile output"


# ── Private alias block ───────────────────────────────────────────────────────


def test_alias_patient_id_stored_in_private_block():
    """alias_patient_id is stored in a DICOM_PLATFORM private block after anonymise()."""
    raw = _make_dicom_bytes()
    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    block = ds.private_block(0x0009, "DICOM_PLATFORM")
    assert block is not None
    elem = block[0x01]
    assert elem.value == _ALIAS_PATIENT_ID


def test_alias_added_after_remove_private_tags():
    """The alias private block survives even when existing private tags are stripped."""
    raw = _make_dicom_bytes(include_existing_private=True)
    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    assert pydicom.tag.Tag(0x0009, 0x0011) not in ds
    block = ds.private_block(0x0009, "DICOM_PLATFORM")
    assert block[0x01].value == _ALIAS_PATIENT_ID


# ── Error handling ────────────────────────────────────────────────────────────


def test_anonymise_raises_on_invalid_dicom():
    """anonymise() raises InvalidDicomError when passed non-DICOM bytes."""
    garbage = b"this is not a dicom file at all"

    with pytest.raises(pydicom.errors.InvalidDicomError):
        anonymise(garbage, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)


# ── SHA-256 checksums ─────────────────────────────────────────────────────────


def test_anonymised_bytes_differ_from_original():
    """The anonymised DICOM bytes differ from the original (PHI was actually stripped)."""
    raw = _make_dicom_bytes()
    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    assert result_bytes != raw


# ── Profile: AI-Friendly — retain demographic tags ────────────────────────────

# AI-Friendly profile keeps PatientAge, PatientSex, PatientSize, PatientWeight
_AI_FRIENDLY_CONFIG: dict[str, str] = {
    "00100040": "keep",   # PatientSex
    "00101010": "keep",   # PatientAge
    "00101020": "keep",   # PatientSize
    "00101030": "keep",   # PatientWeight
    "00100010": "remove", # PatientName still removed
    "00100020": "remove", # PatientID still removed
    "00100030": "remove", # PatientBirthDate still removed
}


def test_ai_friendly_retains_patient_sex():
    """AI-Friendly profile with 'keep' action leaves PatientSex (0010,0040) intact."""
    raw = _make_dicom_bytes(patient_sex="M")
    result_bytes, _ = anonymise(
        raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID,
        profile_config=_AI_FRIENDLY_CONFIG, base_profile="ai_friendly",
    )

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    assert Tag(0x0010, 0x0040) in ds
    assert str(ds.PatientSex) == "M"


def test_ai_friendly_retains_patient_age():
    """AI-Friendly profile with 'keep' action leaves PatientAge (0010,1010) intact."""
    raw = _make_dicom_bytes(patient_age="044Y")
    result_bytes, _ = anonymise(
        raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID,
        profile_config=_AI_FRIENDLY_CONFIG, base_profile="ai_friendly",
    )

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    assert Tag(0x0010, 0x1010) in ds
    assert str(ds.PatientAge) == "044Y"


def test_ai_friendly_still_removes_patient_name():
    """AI-Friendly profile removes PatientName even though demographics are kept."""
    raw = _make_dicom_bytes(patient_name="Test^Patient")
    result_bytes, _ = anonymise(
        raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID,
        profile_config=_AI_FRIENDLY_CONFIG, base_profile="ai_friendly",
    )

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    assert Tag(0x0010, 0x0010) not in ds


# ── Profile: date offset ──────────────────────────────────────────────────────


def test_date_offset_shifts_study_date():
    """'offset' action on StudyDate (0008,0020) shifts the date by date_offset_days."""
    raw = _make_dicom_bytes(study_date="20240315")
    profile = {"00080020": "offset"}  # offset StudyDate only

    result_bytes, _ = anonymise(
        raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID,
        profile_config=profile, date_offset_days=30,
    )

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    # 20240315 + 30 days = 20240414
    assert str(ds.StudyDate) == "20240414"


def test_date_offset_consistent_within_study():
    """The same date_offset_days applied to two files shifts both by the same amount."""
    raw1 = _make_dicom_bytes(study_date="20240101")
    raw2 = _make_dicom_bytes(study_date="20240201")
    profile = {"00080020": "offset"}
    offset = 60

    result1, _ = anonymise(raw1, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID, profile_config=profile, date_offset_days=offset)
    result2, _ = anonymise(raw2, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID, profile_config=profile, date_offset_days=offset)

    ds1 = pydicom.dcmread(io.BytesIO(result1))
    ds2 = pydicom.dcmread(io.BytesIO(result2))
    # 20240101 + 60 = 20240301, 20240201 + 60 = 20240401
    assert str(ds1.StudyDate) == "20240301"
    assert str(ds2.StudyDate) == "20240401"


def test_offset_on_non_date_tag_falls_back_to_remove():
    """'offset' applied to a non-date VR tag deletes the element (safe fallback)."""
    raw = _make_dicom_bytes(patient_name="Smith^John")
    # Applying offset to PatientName (PN VR) should delete it
    profile = {"00100010": "offset"}

    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID, profile_config=profile, date_offset_days=10)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    assert Tag(0x0010, 0x0010) not in ds


def test_offset_da_helper():
    """_offset_da shifts YYYYMMDD correctly across month boundaries."""
    assert _offset_da("20240101", 31) == "20240201"
    assert _offset_da("20240228", 1) == "20240229"   # 2024 is a leap year
    assert _offset_da("20240101", -1) == "20231231"  # crosses year boundary


def test_offset_dt_helper():
    """_offset_dt shifts date portion of DT string, preserving time component."""
    result = _offset_dt("20240101120000.000000", 10)
    assert result == "20240111120000.000000"


def test_offset_da_raises_on_invalid_string():
    """_offset_da raises ValueError/IndexError for unparseable input.

    Callers (e.g. _apply_date_offset) must catch and delete the element to
    avoid writing through an unshifted value that may still contain PHI.
    """
    with pytest.raises((ValueError, IndexError)):
        _offset_da("INVALID", 10)
    with pytest.raises((ValueError, IndexError)):
        _offset_da("", 10)


# ── Profile: replace action ───────────────────────────────────────────────────


def test_replace_action_sets_dummy_patient_name():
    """'replace' action on PatientName sets a dummy PN value, does not remove."""
    raw = _make_dicom_bytes(patient_name="Real^Patient")
    profile = {"00100010": "replace"}

    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID, profile_config=profile)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    assert Tag(0x0010, 0x0010) in ds
    assert str(ds.PatientName) != "Real^Patient"  # value replaced
    assert "ANONYMOUS" in str(ds.PatientName).upper()


# ── Profile: Research — retain safe private tags ──────────────────────────────


def test_research_profile_retains_private_tags():
    """Research (base_profile='research') does NOT call remove_private_tags()."""
    raw = _make_dicom_bytes(include_existing_private=True)

    result_bytes, _ = anonymise(
        raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID,
        profile_config={}, base_profile="research",
    )

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    # Original private tag (0009,0011) should survive for 'research' profile
    assert pydicom.tag.Tag(0x0009, 0x0011) in ds


def test_non_research_profile_removes_private_tags():
    """Non-research profiles always call remove_private_tags()."""
    raw = _make_dicom_bytes(include_existing_private=True)

    for bp in (None, "strict", "ai_friendly"):
        result_bytes, _ = anonymise(
            raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID,
            profile_config={}, base_profile=bp,
        )
        ds = pydicom.dcmread(io.BytesIO(result_bytes))
        assert pydicom.tag.Tag(0x0009, 0x0011) not in ds, (
            f"Private tag survived for base_profile={bp!r}"
        )


# ── Compliance tags ───────────────────────────────────────────────────────────


def test_patient_identity_removed_tag_set():
    """(0012,0062) PatientIdentityRemoved is set to 'YES' after anonymise()."""
    raw = _make_dicom_bytes()
    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    assert Tag(0x0012, 0x0062) in ds
    assert str(ds.PatientIdentityRemoved) == "YES"


def test_deidentification_code_sequence_set():
    """(0012,0064) DeidentificationMethodCodeSequence is populated after anonymise()."""
    raw = _make_dicom_bytes()
    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    assert Tag(0x0012, 0x0064) in ds
    seq = ds.DeidentificationMethodCodeSequence
    assert len(seq) >= 1
    code_values = [item.CodeValue for item in seq]
    assert "113100" in code_values  # Basic Profile always present


def test_strict_profile_only_113100_code():
    """Strict profile sets only code 113100 (no date offset, no demographics retained)."""
    codes = _determine_compliance_codes({}, base_profile=None)
    assert codes == ["113100"]


def test_ai_friendly_includes_113106_and_113108():
    """AI-Friendly profile sets 113100 + 113106 (offset dates) + 113108 (keep demographics)."""
    profile = {
        "00080020": "offset",
        "00101010": "keep",
        "00101020": "keep",
        "00101030": "keep",
        "00100040": "keep",
    }
    codes = _determine_compliance_codes(profile, base_profile="ai_friendly")
    assert "113100" in codes
    assert "113106" in codes
    assert "113108" in codes


def test_research_profile_includes_113111():
    """Research profile adds 113111 (Retain Safe Private) to the code sequence."""
    profile = {
        "00080020": "offset",
        "00101010": "keep",
        "00101020": "keep",
        "00101030": "keep",
        "00100040": "keep",
    }
    codes = _determine_compliance_codes(profile, base_profile="research")
    assert "113111" in codes


def test_no_113106_when_no_date_offsets():
    """113106 is absent when no date tags have 'offset' action."""
    codes = _determine_compliance_codes({"00100010": "remove"}, base_profile=None)
    assert "113106" not in codes


def test_no_113108_when_demographics_partially_kept():
    """113108 is absent if only some (not all) demographic tags are 'keep'."""
    # Only PatientSex kept — PatientAge, Size, Weight are missing → not 113108
    codes = _determine_compliance_codes({"00100040": "keep"}, base_profile=None)
    assert "113108" not in codes


# ── Unknown tag action ─────────────────────────────────────────────────────────


def test_unknown_profile_action_falls_back_to_remove():
    """An unrecognised action string in profile_config removes the tag."""
    raw = _make_dicom_bytes(patient_name="ShouldBeGone")
    profile = {"00100010": "frobnicate"}  # unknown action

    result_bytes, _ = anonymise(raw, _ALIAS_PATIENT_ID, _ALIAS_STUDY_UID, profile_config=profile)

    ds = pydicom.dcmread(io.BytesIO(result_bytes))
    assert Tag(0x0010, 0x0010) not in ds
