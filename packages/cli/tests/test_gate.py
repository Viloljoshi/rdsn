"""Assurance Gate: burnt-in pixel PHI detection folded into the tag verdict."""

import pytest

from radiantshield_cli import gate

try:
    from radiantshield_anonymiser import pixel_redaction_available
    _PIXELS = pixel_redaction_available()
except Exception:  # noqa: BLE001
    _PIXELS = False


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
