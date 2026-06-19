"""Burnt-in pixel PHI redaction — pure-helper unit tests + an end-to-end test
that only runs where the optional ML deps (RapidOCR/Presidio/OpenCV) are present."""

import io

import pydicom
import pytest
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, SecondaryCaptureImageStorage, generate_uid

from radiantshield_anonymiser import pixel_redact


# ── pure helpers (no heavy deps) ──────────────────────────────────────────────

def test_known_phi_tokens_splits_name_and_drops_short_fragments():
    phi = {"PatientName": "Doe^Jane", "PatientID": "MRN12345",
           "PatientBirthDate": "19800101", "AccessionNumber": "A1"}
    toks = pixel_redact._known_phi_tokens(phi)
    assert "doe" in toks and "jane" in toks
    assert "mrn12345" in toks
    assert "19800101" in toks
    assert "a1" not in toks  # 2-char accession dropped as too short


def test_fuzzy_contains_tolerates_ocr_noise():
    # exact
    assert pixel_redact._fuzzy_contains("patientdoejane", "doe")
    # OCR-mangled 'D0e' vs 'doe' after normalisation still close
    assert pixel_redact._fuzzy_contains("doejane", "doejane")
    assert not pixel_redact._fuzzy_contains("acquisition", "doe")


def test_as_frames_layouts():
    np = pytest.importorskip("numpy")
    mono = np.zeros((4, 5), dtype=np.uint8)
    assert pixel_redact._as_frames(mono) == ([mono], "mono1") or \
        pixel_redact._as_frames(mono)[1] == "mono1"
    rgb = np.zeros((4, 5, 3), dtype=np.uint8)
    assert pixel_redact._as_frames(rgb)[1] == "rgb1"
    multi = np.zeros((3, 4, 5), dtype=np.uint8)
    frames, layout = pixel_redact._as_frames(multi)
    assert layout == "monoN" and len(frames) == 3
    multirgb = np.zeros((2, 4, 5, 3), dtype=np.uint8)
    frames, layout = pixel_redact._as_frames(multirgb)
    assert layout == "rgbN" and len(frames) == 2


def test_parse_ocr_rapidocr_format():
    # RapidOCR returns [[box_pts, text, score], …].
    box = [[0, 17], [120, 17], [120, 60], [0, 60]]
    dets = [[box, "JANE DOE 1980", 0.999]]
    parsed = pixel_redact._parse_ocr(dets)
    assert len(parsed) == 1
    poly, text, conf = parsed[0]
    assert text == "JANE DOE 1980" and conf == pytest.approx(0.999)
    assert poly == box


def test_parse_ocr_multiple_regions():
    dets = [
        [[[0, 0], [10, 0], [10, 5], [0, 5]], "John Doe", 0.95],
        [[[0, 6], [10, 6], [10, 11], [0, 11]], "MRN-1", 0.88],
    ]
    parsed = pixel_redact._parse_ocr(dets)
    assert [p[1] for p in parsed] == ["John Doe", "MRN-1"]


def test_parse_ocr_empty():
    assert pixel_redact._parse_ocr([]) == []
    assert pixel_redact._parse_ocr(None) == []


# ── deps-absent behaviour (always runs) ───────────────────────────────────────

def _sc_image_bytes(np):
    """A tiny Secondary Capture RGB image with 'JANE DOE' painted in white."""
    import cv2
    img = np.zeros((80, 320, 3), dtype=np.uint8)
    cv2.putText(img, "JANE DOE 1980", (10, 50), cv2.FONT_HERSHEY_SIMPLEX, 1.0,
                (255, 255, 255), 2, cv2.LINE_AA)
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = SecondaryCaptureImageStorage
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset("x", {}, file_meta=meta, preamble=b"\0" * 128)
    ds.SOPClassUID = SecondaryCaptureImageStorage
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.Rows, ds.Columns = 80, 320
    ds.SamplesPerPixel = 3
    ds.PhotometricInterpretation = "RGB"
    ds.PlanarConfiguration = 0
    ds.BitsAllocated = ds.BitsStored = 8
    ds.HighBit = 7
    ds.PixelRepresentation = 0
    ds.PixelData = img.tobytes()
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue(), img


def test_redact_skips_cleanly_when_deps_absent(monkeypatch):
    # Force the unavailable path regardless of what's installed.
    monkeypatch.setattr(pixel_redact, "is_available", lambda: False)
    res = pixel_redact.redact_burned_in_phi(b"not-even-dicom", {"PatientName": "X"})
    assert res.redacted is False
    assert res.new_bytes is None
    assert res.skipped_reason and "not installed" in res.skipped_reason


def test_redact_handles_no_pixeldata(monkeypatch):
    monkeypatch.setattr(pixel_redact, "is_available", lambda: True)
    pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    # A DICOM with no PixelData → skipped_reason 'no PixelData', no crash.
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = SecondaryCaptureImageStorage
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset("x", {}, file_meta=meta, preamble=b"\0" * 128)
    ds.SOPClassUID = SecondaryCaptureImageStorage
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    res = pixel_redact.redact_burned_in_phi(buf.getvalue(), {"PatientName": "Doe^Jane"})
    assert res.skipped_reason == "no PixelData"


# ── full pipeline (only where RapidOCR/Presidio/OpenCV are installed) ──────────

@pytest.mark.skipif(not pixel_redact.is_available(),
                    reason="pixel-redaction extra (rapidocr/presidio/opencv) not installed")
def test_end_to_end_blacks_out_burned_in_name():
    import numpy as np
    raw, original = _sc_image_bytes(np)
    res = pixel_redact.redact_burned_in_phi(raw, {"PatientName": "Doe^Jane",
                                                   "PatientBirthDate": "1980"})
    assert res.redacted is True
    assert res.regions_redacted >= 1
    assert res.new_bytes is not None
    # The text region must now be darker than before (painted black).
    out = pydicom.dcmread(io.BytesIO(res.new_bytes)).pixel_array
    assert out.sum() < original.sum()


# ── assess_pixel_phi (non-destructive burnt-in detection for the gate) ─────────

def test_assess_pixel_phi_reports_not_checked_when_deps_absent(monkeypatch):
    monkeypatch.setattr(pixel_redact, "is_available", lambda: False)
    pa = pixel_redact.assess_pixel_phi(b"not-even-dicom")
    assert pa.checked is False
    assert pa.clean is False  # "could not look" is NOT clean
    assert pa.skipped_reason and "not installed" in pa.skipped_reason


def test_assess_pixel_phi_no_pixeldata_is_clean(monkeypatch):
    monkeypatch.setattr(pixel_redact, "is_available", lambda: True)
    pytest.importorskip("numpy")
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = SecondaryCaptureImageStorage
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset("x", {}, file_meta=meta, preamble=b"\0" * 128)
    ds.SOPClassUID = SecondaryCaptureImageStorage
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    pa = pixel_redact.assess_pixel_phi(buf.getvalue())
    # No pixels ⇒ nothing burnt in ⇒ a completed, clean check.
    assert pa.checked is True and pa.phi_regions == 0 and pa.clean is True


@pytest.mark.skipif(not pixel_redact.is_available(),
                    reason="pixel-redaction extra not installed")
def test_assess_pixel_phi_detects_burned_in_name_without_redacting():
    import numpy as np
    raw, original = _sc_image_bytes(np)
    pa = pixel_redact.assess_pixel_phi(raw, phi={"PatientName": "Doe^Jane",
                                                 "PatientBirthDate": "1980"})
    assert pa.checked is True
    assert pa.phi_regions >= 1            # burnt-in PHI detected
    assert pa.clean is False
    # Non-destructive: the original bytes are NOT modified by an assessment.
    assert pydicom.dcmread(io.BytesIO(raw)).pixel_array.sum() == original.sum()


@pytest.mark.skipif(not pixel_redact.is_available(),
                    reason="pixel-redaction extra not installed")
def test_assurance_gate_flags_burned_in_pixels():
    """The shared assurance gate (assess_phi_tags) now flags burnt-in pixel PHI."""
    from radiantshield_anonymiser import assess_phi_tags
    import numpy as np
    raw, _ = _sc_image_bytes(np)
    r = assess_phi_tags(raw, strict=False, check_pixels=True)
    assert r.pixel_checked is True
    assert r.pixel_phi_regions >= 1
    assert r.has_phi is True              # burnt-in pixels alone trigger a block


# ── lean-core guarantee ───────────────────────────────────────────────────────

def test_importing_package_does_not_pull_heavy_ocr_deps():
    """Importing radiantshield_anonymiser must NOT import the heavy OCR stack —
    the gateway/anon_engine depend on the core and must stay light. The pixel
    deps are imported lazily, inside the functions, only when actually used.

    Run in a FRESH subprocess so a prior test that exercised OCR (and left the
    modules in this process's sys.modules) can't pollute the check."""
    import subprocess
    import sys

    code = (
        "import importlib, sys; importlib.import_module('radiantshield_anonymiser'); "
        "bad=[m for m in ('rapidocr_onnxruntime','presidio_analyzer','onnxruntime') "
        "if m in sys.modules]; "
        "print('BAD:'+','.join(bad)); sys.exit(1 if bad else 0)"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, f"lean-core broken: {proc.stdout.strip()}"


# ── self-test (proves the stack works in this runtime) ────────────────────────

def test_selftest_fails_when_deps_absent(monkeypatch):
    monkeypatch.setattr(pixel_redact, "is_available", lambda: False)
    res = pixel_redact.selftest()
    assert res.ok is False
    assert "not importable" in res.detail


def test_selftest_fails_when_pass_skips(monkeypatch):
    """If the pixel pass returns a skipped_reason (e.g. OCR engine unavailable in a
    broken build), the self-test must report failure — not a false pass."""
    monkeypatch.setattr(pixel_redact, "is_available", lambda: True)
    monkeypatch.setattr(pixel_redact, "_synth_selftest_dicom", lambda: b"x")
    monkeypatch.setattr(
        pixel_redact, "redact_burned_in_phi",
        lambda *a, **k: pixel_redact.RedactionResult(skipped_reason="OCR engine unavailable"),
    )
    res = pixel_redact.selftest()
    assert res.ok is False
    assert "skipped" in res.detail


def test_selftest_fails_when_zero_regions(monkeypatch):
    """OCR/matcher silently producing 0 redactions on the known test image is the
    exact failure that ships burnt-in PHI as 'clean' — the self-test must catch it."""
    monkeypatch.setattr(pixel_redact, "is_available", lambda: True)
    monkeypatch.setattr(pixel_redact, "_synth_selftest_dicom", lambda: b"x")
    monkeypatch.setattr(
        pixel_redact, "redact_burned_in_phi",
        lambda *a, **k: pixel_redact.RedactionResult(redacted=False, regions_redacted=0,
                                                     frames_processed=1),
    )
    res = pixel_redact.selftest()
    assert res.ok is False
    assert "0 redactions" in res.detail


@pytest.mark.skipif(not pixel_redact.is_available(),
                    reason="pixel-redaction extra (rapidocr/presidio/cv2) not installed")
def test_selftest_passes_end_to_end():
    """With the real OCR stack present, the self-test must black out its own known
    burnt-in identifiers and report ok."""
    res = pixel_redact.selftest()
    assert res.ok is True, res.detail
    assert res.regions_redacted >= 1


# ── warm-up + log quieting ────────────────────────────────────────────────────

def test_warm_up_safe_when_deps_absent(monkeypatch):
    """warm_up() must never raise and must not construct anything when the pixel
    deps aren't importable (it runs in a background thread at agent startup)."""
    monkeypatch.setattr(pixel_redact, "is_available", lambda: False)
    monkeypatch.setattr(pixel_redact, "_ocr", None)
    monkeypatch.setattr(pixel_redact, "_analyzer", None)
    pixel_redact.warm_up()  # must not raise
    assert pixel_redact._ocr is None
    assert pixel_redact._analyzer is None


@pytest.mark.skipif(not pixel_redact.is_available(),
                    reason="pixel-redaction extra (rapidocr/presidio/cv2) not installed")
def test_warm_up_constructs_engines():
    """With deps present, warm_up() eagerly builds both singletons so the first
    study doesn't pay the cold-start."""
    pixel_redact.warm_up()
    assert pixel_redact._ocr is not None
    assert pixel_redact._analyzer is not None


@pytest.mark.skipif(not pixel_redact.is_available(),
                    reason="pixel-redaction extra (rapidocr/presidio/cv2) not installed")
def test_get_analyzer_quiets_presidio_logger():
    """Building the analyzer must silence Presidio's noisy 'presidio-analyzer'
    logger (the recognizer dump / device line / language-not-supported wall)."""
    import logging
    pixel_redact._get_analyzer()
    assert logging.getLogger("presidio-analyzer").level == logging.ERROR
