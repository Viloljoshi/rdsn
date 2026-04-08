"""DICOM Safe Harbor PHI tag removal and alias injection.

Implements DICOM PS3.15 E.1 Basic Application Level Confidentiality Profile:
  1. Walk all tags (including sequences) and delete PHI-bearing elements.
  2. Remove all private (odd-group) tags via ds.remove_private_tags().
  3. Replace StudyInstanceUID with an alias so study correlation is preserved.
  4. Embed alias_patient_id in a DICOM_PLATFORM private block AFTER removing
     private tags — this ensures the alias survives the anonymisation pass.

Security note: Tags are deleted, not zeroed. A recipient cannot distinguish
between "never present" and "redacted" — which is correct for Safe Harbor.

Critical ordering:
    ds.walk(_remove_phi_callback)  →  ds.remove_private_tags()  →  embed alias

If the alias private block were embedded before remove_private_tags(), it would
be erased along with all other private tags.
"""

import io
import logging
from typing import Any

import pydicom

# Treat malformed private tags (odd byte length) as Unknown VR instead of
# raising BytesLengthException — some scanner vendors embed non-standard
# private elements (e.g. GE tag 0009,109D) that pydicom cannot parse strictly.
pydicom.config.convert_wrong_length_to_UN = True

from pydicom.dataset import Dataset
from pydicom.tag import Tag
from pydicom.uid import generate_uid

logger = logging.getLogger(__name__)

# ── PS3.15 E.1 Safe Harbor deidentification attribute set ────────────────────
# Defined as raw Tag objects so matching is tag-number based, not keyword based.
# This is robust against pydicom version differences in keyword mappings.
#
# The set covers 36 attributes from the DICOM standard confidentiality profile.
# Additional attributes (InstanceCreatorUID, device UIDs, overlay data, etc.)
# may be relevant for production use but are out of scope for demo scope.

_PHI_TAGS: frozenset[Tag] = frozenset([
    # Patient identification
    Tag(0x0010, 0x0010),  # PatientName
    Tag(0x0010, 0x0020),  # PatientID
    Tag(0x0010, 0x0030),  # PatientBirthDate
    Tag(0x0010, 0x0040),  # PatientSex
    Tag(0x0010, 0x1000),  # OtherPatientIDs
    Tag(0x0010, 0x1001),  # OtherPatientNames
    Tag(0x0010, 0x1090),  # MedicalRecordLocator
    # Patient demographics
    Tag(0x0010, 0x1010),  # PatientAge
    Tag(0x0010, 0x1020),  # PatientSize
    Tag(0x0010, 0x1030),  # PatientWeight
    Tag(0x0010, 0x1040),  # PatientAddress
    Tag(0x0010, 0x2000),  # MedicalAlerts
    Tag(0x0010, 0x2110),  # Allergies
    Tag(0x0010, 0x2150),  # CountryOfResidence
    Tag(0x0010, 0x2152),  # RegionOfResidence
    Tag(0x0010, 0x2154),  # PatientTelephoneNumbers
    Tag(0x0010, 0x2160),  # EthnicGroup
    Tag(0x0010, 0x21C0),  # PregnancyStatus
    Tag(0x0010, 0x21D0),  # LastMenstrualDate
    Tag(0x0010, 0x2297),  # ResponsiblePerson
    Tag(0x0010, 0x2299),  # ResponsibleOrganization
    Tag(0x0010, 0x4000),  # PatientComments
    # Institution / facility
    Tag(0x0008, 0x0080),  # InstitutionName
    Tag(0x0008, 0x0081),  # InstitutionAddress
    Tag(0x0008, 0x0082),  # InstitutionCodeSequence
    Tag(0x0008, 0x1040),  # InstitutionalDepartmentName
    # Referring and performing physicians
    Tag(0x0008, 0x0090),  # ReferringPhysicianName
    Tag(0x0008, 0x0092),  # ReferringPhysicianAddress
    Tag(0x0008, 0x0094),  # ReferringPhysicianTelephoneNumbers
    Tag(0x0008, 0x1048),  # PhysiciansOfRecord
    Tag(0x0008, 0x1050),  # PerformingPhysicianName
    Tag(0x0008, 0x1060),  # NameOfPhysiciansReadingStudy
    Tag(0x0008, 0x1070),  # OperatorsName
    Tag(0x0008, 0x1080),  # AdmittingDiagnosesDescription
    # Study and series descriptions (may contain PHI in free text)
    Tag(0x0008, 0x1030),  # StudyDescription
    Tag(0x0008, 0x103E),  # SeriesDescription
    Tag(0x0008, 0x2111),  # DerivationDescription
])

# Private block creator name — stored in the DICOM file alongside alias elements
_PRIVATE_BLOCK_CREATOR = "DICOM_PLATFORM"


def _remove_phi_callback(ds: Dataset, element: Any) -> None:
    """Walk callback — delete this element if its tag is in the PHI set.

    pydicom.Dataset.walk() calls this for every element in the dataset,
    recursing into sequences automatically. The `ds` argument is always the
    direct parent dataset of `element`, so `del ds[element.tag]` is safe.
    """
    if element.tag in _PHI_TAGS:
        del ds[element.tag]


def extract_phi(ds: Dataset) -> dict[str, str]:
    """Extract PHI tag values from a parsed Dataset before stripping.

    Returns a flat dict keyed by pydicom keyword (or hex tag string as fallback)
    with string-coerced values. Called before ds.walk() so the returned values
    contain the original identifiers.

    Tags not present in the dataset are silently omitted.
    """
    phi: dict[str, str] = {}
    for tag in _PHI_TAGS:
        if tag not in ds:
            continue
        elem = ds[tag]
        # Use the keyword name if pydicom knows it, else fall back to hex
        key = elem.keyword if elem.keyword else f"{tag.group:04X},{tag.element:04X}"
        try:
            phi[key] = str(elem.value)
        except Exception:
            # Corrupt element value — log and skip rather than crash
            logger.warning("Could not stringify PHI element %s — skipping", tag)
    return phi


def anonymise(
    raw_bytes: bytes,
    alias_patient_id: str,
    alias_study_uid: str,
) -> tuple[bytes, dict[str, str]]:
    """Strip PHI tags from DICOM bytes and replace identifiers with aliases.

    Steps (order is critical):
        1. Parse raw_bytes with dcmread().
        2. Extract PHI dict BEFORE any stripping.
        3. Walk all elements (including sequences) and delete PHI tags.
        4. Remove all private (odd-group) tags.
        5. Replace StudyInstanceUID with alias_study_uid.
        6. Regenerate SOPInstanceUID (each anonymised instance must be unique).
        7. Embed alias_patient_id in a DICOM_PLATFORM private block.
        8. Serialise to bytes via save_as().

    Args:
        raw_bytes: Raw DICOM Part 10 file bytes.
        alias_patient_id: Alias identifier for this patient/study (UUID string).
        alias_study_uid: DICOM UID to replace StudyInstanceUID.

    Returns:
        (anonymised_bytes, phi_dict) where phi_dict is the extracted PHI
        mapping (keyword → value string) captured before removal.

    Raises:
        pydicom.errors.InvalidDicomError: If raw_bytes is not valid DICOM.
    """
    ds = pydicom.dcmread(io.BytesIO(raw_bytes))

    # ── Step 2: Extract PHI before any modification ──────────────────────────
    phi_dict = extract_phi(ds)

    # ── Step 3: Strip PHI tags recursively (including inside sequences) ──────
    ds.walk(_remove_phi_callback)

    # ── Step 4: Remove all private (odd-group) tags ──────────────────────────
    ds.remove_private_tags()

    # ── Step 5: Replace StudyInstanceUID with alias ──────────────────────────
    # Safe Harbor requires UID replacement (not deletion) to preserve study
    # correlation across series/instances within the same study.
    ds.StudyInstanceUID = alias_study_uid

    # ── Step 6: Regenerate SOPInstanceUID ────────────────────────────────────
    new_sop_uid = generate_uid()
    if hasattr(ds, "SOPInstanceUID"):
        ds.SOPInstanceUID = new_sop_uid
    if hasattr(ds, "file_meta") and hasattr(ds.file_meta, "MediaStorageSOPInstanceUID"):
        ds.file_meta.MediaStorageSOPInstanceUID = new_sop_uid

    # ── Step 7: Embed alias_patient_id in a private block ────────────────────
    # MUST come AFTER remove_private_tags() — any block added before would be
    # erased. The block survives in the anonymised file and is readable by the
    # third-party recipient for correlation with the alias ledger.
    block = ds.private_block(0x0009, _PRIVATE_BLOCK_CREATOR, create=True)
    block.add_new(0x01, "LO", alias_patient_id)

    # ── Step 8: Serialise ─────────────────────────────────────────────────────
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue(), phi_dict
