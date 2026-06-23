"""Tests for the Assurance Gate.

Two areas:
  1. C-STORE SCP event handlers — driven directly (no real network bind),
     mirroring test_dicom_recv.py. The _handle_store path regressed once on
     `from pynetdicom.sop_class import Status` (no such name), which made every
     incoming C-STORE crash while C-ECHO still worked. These assert the handler
     returns the plain int status codes pynetdicom expects.
  2. Burnt-in pixel PHI detection folded into the tag verdict (needs the pixel
     extra; those tests skip when rapidocr/presidio/cv2 aren't installed).
"""

import types

import pytest
from pydicom.dataset import Dataset

from radiantshield_cli import gate
from radiantshield_cli.gate import (
    AssuranceGate,
    STATUS_OUT_OF_RESOURCES,
    STATUS_SUCCESS,
)

try:
    from radiantshield_anonymiser import pixel_redaction_available
    _PIXELS = pixel_redaction_available()
except Exception:  # noqa: BLE001
    _PIXELS = False


def _cfg():
    # __init__ only stashes cfg; the store/buffer path never touches it.
    return types.SimpleNamespace(org_id="test-org")


def _gate():
    return AssuranceGate(_cfg(), gate_ae="RS_GATE", gate_port=11121)


def _ds(study_uid="1.2.3.4"):
    ds = Dataset()
    ds.StudyInstanceUID = study_uid
    return ds


def _store_event(ds):
    return types.SimpleNamespace(dataset=ds, file_meta=None)


def test_store_returns_success_status_int():
    """Regression: must return the plain int 0x0000, not reference a
    non-existent pynetdicom `Status` enum."""
    gate = _gate()
    assert gate._handle_store(_store_event(_ds())) == STATUS_SUCCESS
    assert STATUS_SUCCESS == 0x0000


def test_store_buffers_datasets_per_study():
    gate = _gate()
    gate._handle_store(_store_event(_ds("1.2.3")))
    gate._handle_store(_store_event(_ds("1.2.3")))
    gate._handle_store(_store_event(_ds("9.9.9")))
    assert len(gate._buffers["1.2.3"]) == 2
    assert len(gate._buffers["9.9.9"]) == 1


def test_store_error_returns_out_of_resources():
    """A malformed event (no .dataset) is caught — handler returns 0xA700,
    never raises into pynetdicom."""
    g = _gate()
    assert g._handle_store(types.SimpleNamespace()) == STATUS_OUT_OF_RESOURCES


# ── Burnt-in pixel PHI detection (PR #39, folded into the tag verdict) ──────────


def _dicom_with_text(lines, *, ps315_clean=False):
    """A single-frame DICOM with `lines` burned into the pixels. Needs the pixel
    extra (cv2/numpy). When ps315_clean, also set the PS3.15 compliance tags so
    the TAG verdict alone would be confirmed_clean."""
    import cv2
    import numpy as np
    from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
    from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, generate_uid

    img = np.zeros((320, 480), dtype=np.uint8)
    y = 90
    for line in lines:
        cv2.putText(img, line, (20, y), cv2.FONT_HERSHEY_SIMPLEX, 1.3, 255, 3)
        y += 90

    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = CTImageStorage
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(None, {}, file_meta=meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = CTImageStorage
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.StudyInstanceUID = generate_uid()
    ds.Modality = "CT"
    ds.Rows, ds.Columns = img.shape
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.BitsAllocated = 8
    ds.BitsStored = 8
    ds.HighBit = 7
    ds.PixelRepresentation = 0
    ds.PixelData = img.tobytes()
    if ps315_clean:
        ds.PatientIdentityRemoved = "YES"
        item = Dataset()
        item.CodeValue = "113100"
        item.CodingSchemeDesignator = "DCM"
        item.CodeMeaning = "Basic Application Confidentiality Profile"
        ds.DeidentificationMethodCodeSequence = [item]
    return ds


@pytest.mark.skipif(not _PIXELS, reason="pixel extra (rapidocr/presidio/cv2) not installed")
def test_check_pixels_flags_burnt_in_name():
    ds = _dicom_with_text(["Patient: Sarah Johnson", "DOB 1985-06-12"])
    res = gate._check_pixels(ds)
    assert res is not None
    assert res.state == "phi_present"
    assert any("burnt-in pixel PHI" in i for i in res.indicators)


@pytest.mark.skipif(not _PIXELS, reason="pixel extra (rapidocr/presidio/cv2) not installed")
def test_verify_dataset_pixel_phi_overrides_tag_clean():
    # Tags are PS3.15-compliant (tag verdict alone = confirmed_clean), but there's
    # PHI burned into the pixels — the gate must FAIL the study, not pass it.
    ds = _dicom_with_text(["Patient: Sarah Johnson"], ps315_clean=True)
    res = gate._verify_dataset(ds)
    assert res.state == "phi_present"


@pytest.mark.skipif(not _PIXELS, reason="pixel extra (rapidocr/presidio/cv2) not installed")
def test_check_pixels_clean_image_returns_none():
    # No burnt-in text at all → pixels verified clean → nothing to add.
    ds = _dicom_with_text([])
    assert gate._check_pixels(ds) is None


def test_check_pixels_never_crashes_the_gate(monkeypatch):
    # If the pixel assessor blows up, the gate flags suspicious — never raises.
    import radiantshield_anonymiser
    monkeypatch.setattr(radiantshield_anonymiser, "assess_pixel_phi",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
                        raising=False)
    from pydicom.dataset import FileDataset, FileMetaDataset
    from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, generate_uid
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = CTImageStorage
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(None, {}, file_meta=meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = CTImageStorage
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    res = gate._check_pixels(ds)
    assert res is not None and res.state == "suspicious"
