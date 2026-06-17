"""Scored dummy-value detection — table-driven tests.

Two layers:
  1. score_value() — pure per-value scoring, including the tricky cases that
     motivated the rewrite (real surname "Unknown", X-fills, multi-value).
  2. classify_dataset() — whole-dataset verdicts against synthetic outputs that
     mimic real third-party anonymisers (CTP, gdcmanon, blanked, raw PHI).
"""

import pydicom
import pytest
from pydicom.dataset import Dataset, FileMetaDataset, FileDataset
from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, generate_uid

from radiantshield_anonymiser import classify_dataset, score_value


# ── score_value: (value, vr, keyword) → expected classification ───────────────
#
# classification ∈ {phi, dummy, ambiguous, empty}

_SCORE_CASES = [
    # ── Real PHI — must be "phi" (a false-negative here is a HIPAA violation) ──
    ("Smith^John",            "PN", "PatientName",     "phi"),
    ("Brzezinski",            "PN", "PatientName",     "phi"),   # single real surname
    ("MRN-00442",             "LO", "PatientID",       "phi"),   # alphanumeric MRN
    ("ACC-2024-0001",         "SH", "AccessionNumber", "phi"),
    ("19850623",              "DA", "PatientBirthDate","phi"),   # plausible birth date
    ("O'Brien^Mary^Anne",     "PN", "PatientName",     "phi"),

    # ── Known dummies — must be "dummy" (high confidence) ─────────────────────
    ("ANONYMOUS^ANONYMOUS",   "PN", "PatientName",     "dummy"),
    ("ANON",                  "SH", "PatientID",       "dummy"),
    ("XXXXXX",                "LO", "PatientID",       "dummy"),   # X-fill
    ("------",                "LO", "PatientName",     "dummy"),   # dash-fill
    ("******",                "LO", "InstitutionName", "dummy"),   # star-fill
    ("19000101",              "DA", "PatientBirthDate","dummy"),   # classic dummy date
    ("REMOVED",               "LO", "InstitutionName", "dummy"),
    ("A-N-O-N",               "SH", "PatientID",       "dummy"),   # punctuation-split anon

    # ── Ambiguous — "Unknown" as a name could be a real surname ──────────────
    ("Unknown",               "PN", "PatientName",     "ambiguous"),

    # ── Empty ─────────────────────────────────────────────────────────────────
    ("",                      "PN", "PatientName",     "empty"),
    ("   ",                   "LO", "PatientID",       "empty"),
]


@pytest.mark.parametrize("value,vr,keyword,expected", _SCORE_CASES)
def test_score_value_classification(value, vr, keyword, expected):
    verdict = score_value(value, vr=vr, keyword=keyword)
    assert verdict.classification == expected, (
        f"{value!r} ({vr}/{keyword}) → {verdict.classification} "
        f"(score={verdict.score}, reason={verdict.reason!r}); expected {expected}"
    )


def test_unknown_in_id_field_is_dummy_not_ambiguous():
    """'Unknown' in an ID field is a strong dummy signal — no real MRN is 'Unknown'.
    (Contrast with the name field, where it could be a real surname.)"""
    assert score_value("Unknown", vr="LO", keyword="PatientID").classification == "dummy"


def test_multivalue_worst_component_wins():
    """A multi-valued element with one real value among dummies → phi (worst wins)."""
    v = score_value("ANON\\Smith^John", vr="PN", keyword="PatientName")
    assert v.classification == "phi"


def test_reason_never_leaks_real_phi():
    """The PHI-safety contract: a value classified as 'phi' must NOT appear in the reason."""
    secret = "Brzezinski"
    v = score_value(secret, vr="PN", keyword="PatientName")
    assert v.classification == "phi"
    assert secret not in v.reason, f"PHI leaked into reason: {v.reason!r}"


def test_reason_may_quote_confirmed_dummy():
    """Dummies are safe to quote — operators need to see what the placeholder was."""
    v = score_value("XXXXXX", vr="LO", keyword="PatientID")
    assert v.classification == "dummy"
    assert "XXXXXX" in v.reason  # safe: it's a confirmed placeholder


# ── classify_dataset: synthetic anonymiser outputs ────────────────────────────

def _ds(**tags) -> Dataset:
    """Build a minimal in-memory dataset with the given top-level tags."""
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = CTImageStorage
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset("x.dcm", {}, file_meta=meta, preamble=b"\0" * 128)
    ds.StudyInstanceUID = generate_uid()
    for k, val in tags.items():
        setattr(ds, k, val)
    return ds


def test_dataset_raw_phi_is_phi_present():
    ds = _ds(PatientName="Smith^John", PatientID="MRN-12345", PatientBirthDate="19850623")
    v = classify_dataset(ds)
    assert v.state == "phi_present"
    # No raw PHI in indicators.
    joined = " ".join(v.phi_indicators + v.suspicious_indicators)
    assert "Smith" not in joined and "MRN-12345" not in joined


def test_dataset_ctp_style_dummies_is_suspicious():
    """CTP-style output: dummy placeholders, no PS3.15 flag → suspicious, not clean."""
    ds = _ds(PatientName="ANONYMOUS^ANONYMOUS", PatientID="ANON", PatientBirthDate="19000101")
    v = classify_dataset(ds)
    assert v.state == "suspicious"


def test_dataset_ps315_compliant_is_confirmed_clean():
    """Blanked values + PS3.15 compliance assertion → confirmed_clean."""
    ds = _ds()
    ds.PatientIdentityRemoved = "YES"
    method = Dataset()
    method.CodeValue = "113100"
    method.CodingSchemeDesignator = "DCM"
    method.CodeMeaning = "Basic Application Confidentiality Profile"
    ds.DeidentificationMethodCodeSequence = [method]
    v = classify_dataset(ds)
    assert v.state == "confirmed_clean"
    assert v.ps315_compliant is True


def test_dataset_clean_by_absence_lower_confidence():
    """No PHI tags and no compliance flag → confirmed_clean but reduced confidence."""
    ds = _ds()  # only StudyInstanceUID, which is remap_uid-exempt
    v = classify_dataset(ds)
    assert v.state == "confirmed_clean"
    assert v.confidence < 0.9  # can't fully assert without the flag


def test_dataset_one_real_phi_among_dummies_is_phi_present():
    """If even one field has real PHI, the whole study fails — worst wins."""
    ds = _ds(PatientName="ANONYMOUS^ANONYMOUS", PatientID="MRN-99887")
    v = classify_dataset(ds)
    assert v.state == "phi_present"


def test_dataset_phi_in_nested_sequence_is_caught():
    """PHI hidden in a sequence item must be detected (recursion via ds.walk)."""
    ds = _ds()
    item = Dataset()
    item.PatientName = "Hidden^Patient"
    ds.RequestAttributesSequence = [item]
    v = classify_dataset(ds)
    assert v.state == "phi_present"
