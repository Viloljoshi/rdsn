"""Burnt-in pixel PHI redaction (one-way / destructive).

Some DICOM images have patient identifiers *painted into the pixels* (ultrasound
banners, secondary-capture screenshots, scanned forms). Metadata anonymisation
cannot touch these — they live in ``PixelData``, not in a tag. This module finds
and blacks them out:

    RapidOCR   → text regions as polygons + their recognised text   (WHERE + WHAT)
    Presidio   → which of those texts are PII (names, dates, IDs, …)
    ledger PHI → fuzzy-match regions against the study's KNOWN identifiers
    OpenCV     → paint an opaque rectangle over each matched region

It is **destructive and not recoverable**: the burnt-in pixels are gone. That is
intentional — the real identity is preserved in the encrypted ledger (from the
metadata step) and the pristine original remains in the hospital PACS, so nothing
of value is lost. No PHI content is ever stored by this module; only a non-PHI
count of how many regions were redacted is returned for audit.

OCR engine: **RapidOCR** (rapidocr-onnxruntime) — ONNX-based, its det/rec/cls
models ship inside the wheel, so it runs fully **offline** and bundles cleanly
into the frozen `rshield` binary (no runtime model download). Presidio + spaCy
(en_core_web_sm) provide generic PII detection; both are MIT and offline.

Dependency note: RapidOCR / Presidio / OpenCV are imported **lazily, inside the
functions**, so importing this module — or the parent package — never pulls them.
The pixel pass runs "always on" *where the deps are importable* (the edge binary,
which now bundles them) and is skipped with a logged notice otherwise (gateway,
anon_engine).
"""

from __future__ import annotations

import io
import logging
import re
import threading
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# PII entity types from Presidio worth redacting on a medical image. Generic
# (PERSON/DATE/…) so it stays modality-agnostic.
_PII_ENTITIES = [
    "PERSON", "DATE_TIME", "PHONE_NUMBER", "EMAIL_ADDRESS",
    "US_SSN", "MEDICAL_LICENSE", "LOCATION", "NRP", "ID",
]

# Minimum OCR confidence to consider a detected region at all.
_MIN_OCR_CONF = 0.30
# Fuzzy-match threshold (0–1) for "this region text IS a known identifier".
_FUZZY_THRESHOLD = 0.80


@dataclass
class RedactionResult:
    """Outcome of a pixel pass over one DICOM. Carries NO PHI content."""

    redacted: bool = False          # were any regions blacked out?
    regions_redacted: int = 0       # total boxes painted (across frames)
    frames_processed: int = 0
    skipped_reason: str | None = None  # set when the pass could not run
    new_bytes: bytes | None = None  # redacted DICOM bytes (None if unchanged)


@dataclass
class PixelAssessment:
    """Non-destructive burnt-in PHI assessment of one DICOM. Carries NO PHI content
    — only counts — so it is safe to log and surface in the dashboard."""

    checked: bool = False           # did OCR actually run? (False where deps absent)
    phi_regions: int = 0            # burnt-in text regions judged to be PHI/PII
    text_regions: int = 0          # total text regions OCR detected
    skipped_reason: str | None = None  # why OCR couldn't run (deps absent, etc.)

    @property
    def clean(self) -> bool:
        """True only when OCR ran AND found no burnt-in PHI. If OCR could not run
        (``checked`` is False) this is False — 'unknown', not 'clean'."""
        return self.checked and self.phi_regions == 0


@dataclass
class SelfTestResult:
    """Outcome of the burnt-in-redaction self-test (see :func:`selftest`). Carries
    NO PHI — only a pass/fail and a human-readable detail string."""

    ok: bool = False
    regions_redacted: int = 0
    detail: str = ""


# ── Availability probe ────────────────────────────────────────────────────────

def is_available() -> bool:
    """True if the optional pixel-redaction dependencies are importable.

    WARNING: this actually IMPORTS the heavy native stack (cv2, onnxruntime,
    presidio/spaCy) — slow (tens of seconds in the frozen binary). Call it only
    when you're about to use the models. For a cheap "is the stack present?"
    pre-flight that does NOT trigger the import (e.g. deciding whether to show a
    startup notice), use :func:`is_installed` instead.
    """
    try:
        import cv2  # noqa: F401
        import numpy  # noqa: F401
        import rapidocr_onnxruntime  # noqa: F401
        from presidio_analyzer import AnalyzerEngine  # noqa: F401
        return True
    except Exception:  # noqa: BLE001 — any import failure ⇒ unavailable
        return False


def is_installed() -> bool:
    """Cheap check that the pixel stack is PRESENT without importing it.

    Uses importlib.util.find_spec so it's near-instant (no native load) — unlike
    :func:`is_available`, which imports the whole stack. Use this for pre-PIN /
    startup decisions where blocking on the heavy import would freeze the UI."""
    import importlib.util
    for mod in ("cv2", "numpy", "rapidocr_onnxruntime", "presidio_analyzer"):
        try:
            if importlib.util.find_spec(mod) is None:
                return False
        except Exception:  # noqa: BLE001 — find_spec can raise on broken pkgs
            return False
    return True


def _pixel_import_report() -> str:
    """Probe each pixel dependency individually and name which import(s) fail and
    why. Used to diagnose a frozen binary where ``is_available()`` is False — the
    blanket probe can't tell numpy from a missing spaCy submodule."""
    probes = [
        ("numpy", lambda: __import__("numpy")),
        ("cv2", lambda: __import__("cv2")),
        ("rapidocr_onnxruntime", lambda: __import__("rapidocr_onnxruntime")),
        ("presidio_analyzer", lambda: __import__("presidio_analyzer.analyzer_engine")),
    ]
    failures = []
    for name, fn in probes:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{name} -> {type(exc).__name__}: {exc}")
    return "; ".join(failures) if failures else "(individual probes all import OK)"


# ── Lazily-built singletons (heavy to construct; reuse across studies) ────────

_ocr = None
_analyzer = None
# True once warmup() has begun loading the models — lets the pipeline skip its
# own "first study: loading…" notice when the agent already owns that messaging.
_warmup_started = False
# Guards so the singletons construct exactly once even if two study threads race
# on first use (double-checked locking below).
_ocr_lock = threading.Lock()
_analyzer_lock = threading.Lock()
# Set once if the OCR engine can't initialise. Latches the pass OFF so we don't
# retry — and spam a traceback — for every subsequent file/study.
_ocr_disabled_reason: str | None = None


def _get_ocr():
    """Construct the RapidOCR engine once. Raises only on the FIRST failure;
    thereafter ``_ocr_disabled_reason`` is set and callers short-circuit.

    RapidOCR (rapidocr-onnxruntime) is ONNX-based: its det/rec/cls models ship
    inside the wheel, so it runs fully offline and bundles cleanly into the
    frozen binary (no runtime model download — verified)."""
    global _ocr
    if _ocr is None:
        with _ocr_lock:
            if _ocr is None:
                from rapidocr_onnxruntime import RapidOCR
                _ocr = RapidOCR()
    return _ocr


def is_warm() -> bool:
    """True if the OCR + PII models are already built (warmup ran or a study loaded
    them). Lets callers skip the 'first study will be slow' notice when it's false."""
    return _ocr is not None and _analyzer is not None


def warmup_in_progress() -> bool:
    """True once warmup() has begun (whether or not it has finished). The pipeline
    uses this to suppress its own 'first study: loading…' notice — the agent's
    warmup already owns that messaging."""
    return _warmup_started


def warmup() -> bool:
    """Eagerly build the OCR + Presidio singletons so the first study doesn't pay
    the ~1-2 min cold-start mid-run (which would freeze a live display, since the
    native model load holds the GIL).

    Call this ONCE at agent startup, off the UI thread. Returns True if the models
    loaded, False if the pixel stack is unavailable or init failed (the caller can
    keep going — studies just stay metadata-only). Never raises.
    """
    global _warmup_started
    _warmup_started = True
    if not is_available():
        return False
    try:
        _get_ocr()
        _get_analyzer()
        return _ocr is not None and _analyzer is not None
    except Exception:  # noqa: BLE001 — warmup is best-effort; first study will retry/skip
        logger.debug("pixel warmup failed", exc_info=True)
        return False


def _get_analyzer():
    global _analyzer
    if _analyzer is None:
        with _analyzer_lock:
            if _analyzer is None:
                # Presidio logs a wall of INFO/WARNING on init — the device line,
                # every loaded recognizer, and "language not supported" skips —
                # all on the 'presidio-analyzer' logger. Quiet it to ERROR BEFORE
                # importing presidio so even import-time logging is suppressed.
                # (Logging only; no behaviour change.)
                logging.getLogger("presidio-analyzer").setLevel(logging.ERROR)

                from presidio_analyzer import AnalyzerEngine
                from presidio_analyzer.nlp_engine import NlpEngineProvider

                # A bare AnalyzerEngine() defaults to spaCy's LARGE model
                # (en_core_web_lg) and tries to DOWNLOAD it on first use — which
                # fails in the frozen binary ("No virtual environment found") and
                # crashes the study. Pin it to the SMALL model we bundle
                # (en_core_web_sm) so it loads offline.
                provider = NlpEngineProvider(nlp_configuration={
                    "nlp_engine_name": "spacy",
                    "models": [{"lang_code": "en", "model_name": "en_core_web_sm"}],
                })
                _analyzer = AnalyzerEngine(
                    nlp_engine=provider.create_engine(), supported_languages=["en"]
                )
    return _analyzer




# ── Matching helpers ──────────────────────────────────────────────────────────

def _normalise(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _known_phi_tokens(phi: dict) -> set[str]:
    """Normalised tokens from the study's known identifiers (name parts, id,
    accession, dates). Used for direct fuzzy matching against OCR text — catches
    identifiers Presidio's generic NER would miss, especially OCR-mangled ones."""
    tokens: set[str] = set()
    for key in ("PatientName", "PatientID", "AccessionNumber", "OtherPatientIDs"):
        val = phi.get(key)
        if not val:
            continue
        # Split PN components ("Doe^Jane") and whitespace into parts.
        for part in re.split(r"[\^\s,]+", str(val)):
            n = _normalise(part)
            if len(n) >= 3:  # ignore 1–2 char fragments (too many false hits)
                tokens.add(n)
    for key in ("PatientBirthDate", "StudyDate", "SeriesDate"):
        val = phi.get(key)
        if val:
            n = _normalise(str(val))
            if len(n) >= 4:
                tokens.add(n)
    return tokens


def _fuzzy_contains(haystack: str, needle: str) -> bool:
    """True if *needle* appears in *haystack* allowing minor OCR noise."""
    if not needle or not haystack:
        return False
    if needle in haystack:
        return True
    # difflib ratio over the best-aligning window — cheap and dependency-free.
    from difflib import SequenceMatcher
    return SequenceMatcher(None, haystack, needle).ratio() >= _FUZZY_THRESHOLD


def _text_is_phi(text: str, phi_tokens: set[str]) -> bool:
    """A region's text is PHI if it matches a known identifier (fuzzy) OR Presidio
    flags it as a PII entity."""
    norm = _normalise(text)
    for tok in phi_tokens:
        if _fuzzy_contains(norm, tok):
            return True
    try:
        results = _get_analyzer().analyze(text=text, entities=_PII_ENTITIES, language="en")
        return any(r.score >= 0.5 for r in results)
    except Exception:  # noqa: BLE001 — analyzer hiccup shouldn't crash the pass
        logger.debug("Presidio analyze failed for a region; treating as non-PII", exc_info=True)
        return False


# ── Core redaction ────────────────────────────────────────────────────────────

def redact_burned_in_phi(anon_bytes: bytes, phi: dict) -> RedactionResult:
    """Black out burnt-in PHI in the pixel data of an (already metadata-anonymised)
    DICOM. Returns a :class:`RedactionResult`; ``new_bytes`` holds the redacted
    DICOM when any region was painted, else None (caller keeps the original).

    Never raises for operational issues — on any failure it returns a result with
    ``skipped_reason`` set so the agent can log and carry on with the metadata-only
    output (fail-safe: a study is never dropped because the pixel pass stumbled).
    """
    global _ocr_disabled_reason

    if not is_available():
        return RedactionResult(skipped_reason="pixel-redaction deps not installed")

    # If the OCR engine already failed to initialise once, don't retry per file.
    if _ocr_disabled_reason is not None:
        return RedactionResult(skipped_reason=_ocr_disabled_reason)

    try:
        import cv2
        import numpy as np
        import pydicom
    except Exception as exc:  # noqa: BLE001
        return RedactionResult(skipped_reason=f"import error: {exc}")

    try:
        ds = pydicom.dcmread(io.BytesIO(anon_bytes))
    except Exception as exc:  # noqa: BLE001
        return RedactionResult(skipped_reason=f"unreadable DICOM: {exc}")

    if "PixelData" not in ds:
        return RedactionResult(skipped_reason="no PixelData")

    try:
        arr = ds.pixel_array  # decodes per transfer syntax (handles compression)
    except Exception as exc:  # noqa: BLE001
        return RedactionResult(skipped_reason=f"could not decode pixels: {exc}")

    phi_tokens = _known_phi_tokens(phi)
    try:
        ocr = _get_ocr()
    except Exception as exc:  # noqa: BLE001 — engine can't init
        _ocr_disabled_reason = (
            "OCR engine unavailable — pixel redaction disabled for this process. "
            f"Detail: {exc}"
        )
        logger.warning("%s", _ocr_disabled_reason)
        return RedactionResult(skipped_reason=_ocr_disabled_reason)

    # Normalise to a list of 2-D frames we can iterate (mono or RGB, multi-frame).
    frames, layout = _as_frames(arr)
    total_regions = 0

    for i, frame in enumerate(frames):
        rgb = _to_uint8_rgb(frame, np)
        try:
            # RapidOCR is callable: engine(img) -> (result, elapse).
            detections, _elapse = ocr(rgb)
        except Exception:  # noqa: BLE001
            logger.debug("OCR failed on frame %d; skipping frame", i, exc_info=True)
            continue
        boxes = _parse_ocr(detections)
        for poly, text, conf in boxes:
            if conf < _MIN_OCR_CONF:
                continue
            if not _text_is_phi(text, phi_tokens):
                continue
            _paint_black(frame, poly, cv2, np)
            total_regions += 1

    if total_regions == 0:
        return RedactionResult(redacted=False, regions_redacted=0,
                               frames_processed=len(frames))

    # Write the redacted pixels back, preserving the original encoding.
    new_arr = _reassemble(frames, layout, np)
    try:
        ds.PixelData = new_arr.astype(arr.dtype).tobytes()
        # If the original was compressed, the raw bytes we just wrote are now
        # uncompressed → reflect that in the transfer syntax.
        _mark_uncompressed_if_needed(ds)
        buf = io.BytesIO()
        ds.save_as(buf, enforce_file_format=True)
        out = buf.getvalue()
    except Exception as exc:  # noqa: BLE001
        return RedactionResult(skipped_reason=f"re-encode failed: {exc}",
                               regions_redacted=total_regions)

    return RedactionResult(redacted=True, regions_redacted=total_regions,
                           frames_processed=len(frames), new_bytes=out)


def assess_pixel_phi(dcm_bytes: bytes, phi: dict | None = None) -> PixelAssessment:
    """Non-destructive check for burnt-in PHI in a DICOM's pixels (for the
    assurance gate). Runs OCR and judges each text region exactly like
    :func:`redact_burned_in_phi`, but **counts** PHI regions instead of painting
    them. ``phi`` is optional — when omitted, detection relies on Presidio PII
    only (suitable for inspecting unknown files); when provided, known
    identifiers are also fuzzy-matched.

    Never raises for operational issues. Returns ``checked=False`` with a
    ``skipped_reason`` where OCR can't run (deps absent / undecodable), so callers
    can tell 'no PHI found' apart from 'could not look'.
    """
    if not is_available():
        return PixelAssessment(skipped_reason="pixel-OCR deps not installed")
    if _ocr_disabled_reason is not None:
        return PixelAssessment(skipped_reason=_ocr_disabled_reason)

    try:
        import numpy as np
        import pydicom
    except Exception as exc:  # noqa: BLE001
        return PixelAssessment(skipped_reason=f"import error: {exc}")

    try:
        ds = pydicom.dcmread(io.BytesIO(dcm_bytes))
    except Exception as exc:  # noqa: BLE001
        return PixelAssessment(skipped_reason=f"unreadable DICOM: {exc}")

    if "PixelData" not in ds:
        # No pixels at all ⇒ nothing burnt in; this is a clean, completed check.
        return PixelAssessment(checked=True, phi_regions=0, text_regions=0)

    try:
        arr = ds.pixel_array
    except Exception as exc:  # noqa: BLE001
        return PixelAssessment(skipped_reason=f"could not decode pixels: {exc}")

    phi_tokens = _known_phi_tokens(phi or {})
    try:
        ocr = _get_ocr()
    except Exception as exc:  # noqa: BLE001
        return PixelAssessment(skipped_reason=f"OCR engine unavailable: {exc}")

    frames, _layout = _as_frames(arr)
    phi_regions = 0
    text_regions = 0
    for i, frame in enumerate(frames):
        rgb = _to_uint8_rgb(frame, np)
        try:
            detections, _elapse = ocr(rgb)
        except Exception:  # noqa: BLE001
            logger.debug("OCR failed on frame %d during assessment", i, exc_info=True)
            continue
        for _poly, text, conf in _parse_ocr(detections):
            if conf < _MIN_OCR_CONF:
                continue
            text_regions += 1
            if _text_is_phi(text, phi_tokens):
                phi_regions += 1

    return PixelAssessment(checked=True, phi_regions=phi_regions, text_regions=text_regions)


# ── Self-test (proves the stack actually works in THIS runtime) ───────────────

def _synth_selftest_dicom() -> bytes:
    """Build an in-memory single-frame DICOM with two known burnt-in identifiers
    (used by :func:`selftest`). Requires the pixel deps (cv2 / numpy / pydicom)."""
    import io

    import cv2
    import numpy as np
    from pydicom.dataset import FileDataset, FileMetaDataset
    from pydicom.uid import CTImageStorage, ExplicitVRLittleEndian, generate_uid

    img = np.zeros((320, 480), dtype=np.uint8)
    cv2.putText(img, "Name: SELFTEST", (20, 130), cv2.FONT_HERSHEY_SIMPLEX, 1.4, 255, 3)
    cv2.putText(img, "ID: ST-12345", (20, 230), cv2.FONT_HERSHEY_SIMPLEX, 1.4, 255, 3)

    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = CTImageStorage
    meta.MediaStorageSOPInstanceUID = generate_uid()
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(None, {}, file_meta=meta, preamble=b"\x00" * 128)
    ds.SOPClassUID = CTImageStorage
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.Modality = "OT"
    ds.Rows, ds.Columns = img.shape
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.BitsAllocated = 8
    ds.BitsStored = 8
    ds.HighBit = 7
    ds.PixelRepresentation = 0
    ds.PixelData = img.tobytes()
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


def selftest() -> SelfTestResult:
    """Prove the burnt-in pixel-redaction stack works *in this runtime*.

    Synthesises a small image with two known burnt-in identifiers, runs the FULL
    OCR → match → paint pipeline against a matching ledger map, and confirms the
    text was actually blacked out. This is the only reliable way to tell a working
    edge from one where the OCR/Presidio stack imported but silently produces
    nothing (the failure mode that ships burnt-in PHI as "anonymised").

    Never raises. Returns ``ok=False`` with a ``detail`` describing the failure —
    used by the agent at startup (fail-closed) and by ``rshield doctor``.
    """
    if not is_available():
        return SelfTestResult(
            ok=False,
            detail="pixel-redaction dependencies not importable in this build — "
                   + _pixel_import_report(),
        )
    try:
        dcm = _synth_selftest_dicom()
        res = redact_burned_in_phi(dcm, {"PatientName": "SELFTEST", "PatientID": "ST-12345"})
        if res.skipped_reason:
            return SelfTestResult(ok=False, detail=f"redaction pass skipped: {res.skipped_reason}")
        if res.regions_redacted < 1:
            return SelfTestResult(
                ok=False,
                regions_redacted=0,
                detail="OCR/matcher produced 0 redactions on a known test image — the "
                       "OCR models or matcher are not functioning in this build",
            )
        # The redaction above only exercised the LEDGER fuzzy-match arm. Explicitly
        # drive Presidio too, so a missing/unloadable spaCy model (e.g. it defaults
        # to en_core_web_lg and tries to download) is caught here instead of silently
        # failing on the first real study. _text_is_phi swallows analyzer errors, so
        # we call the analyzer directly to surface them.
        _get_analyzer().analyze(text="John Smith", entities=["PERSON"], language="en")
        return SelfTestResult(
            ok=True,
            regions_redacted=res.regions_redacted,
            detail=f"redacted {res.regions_redacted} region(s); Presidio NLP engine OK",
        )
    except Exception as exc:  # noqa: BLE001 — a self-test must never crash the caller
        return SelfTestResult(ok=False, detail=f"self-test raised: {exc!r}")


# ── Pixel-array plumbing (frames / photometric / re-encode) ──────────────────

def _as_frames(arr):
    """Return (list_of_2d_or_3d_frames, layout_tag) for iteration. Supports
    single-frame mono (H,W), single RGB (H,W,3), multi-frame mono (N,H,W) and
    multi-frame RGB (N,H,W,3)."""
    ndim = arr.ndim
    if ndim == 2:
        return [arr], "mono1"
    if ndim == 3:
        # (N,H,W) multi-frame mono OR (H,W,3) single RGB — disambiguate by last dim.
        if arr.shape[-1] in (3, 4):
            return [arr], "rgb1"
        return list(arr), "monoN"
    if ndim == 4:
        return list(arr), "rgbN"
    return [arr], "mono1"


def _reassemble(frames, layout, np):
    if layout in ("mono1", "rgb1"):
        return frames[0]
    return np.stack(frames, axis=0)


def _to_uint8_rgb(frame, np):
    """OCR wants an 8-bit 3-channel image. Window/scale mono to 8-bit and stack."""
    f = frame
    if f.ndim == 2:
        f = _to_uint8(f, np)
        return np.stack([f, f, f], axis=-1)
    # already (H,W,3/4)
    f = _to_uint8(f, np)
    return f[..., :3]


def _to_uint8(f, np):
    if f.dtype == np.uint8:
        return f
    fmin, fmax = float(f.min()), float(f.max())
    if fmax <= fmin:
        return np.zeros_like(f, dtype=np.uint8)
    scaled = (f.astype(np.float32) - fmin) / (fmax - fmin) * 255.0
    return scaled.astype(np.uint8)


def _parse_ocr(detections):
    """Normalise RapidOCR output to [(polygon, text, confidence), …].

    RapidOCR (rapidocr-onnxruntime) returns the recognition list as
    ``[[box_pts, text, score], …]`` where ``box_pts`` is four ``[x, y]`` corner
    points. A blank image yields ``None`` → empty list."""
    out: list[tuple] = []
    if not detections:
        return out
    for line in detections:
        try:
            box, text, score = line[0], line[1], line[2]
            poly = box.tolist() if hasattr(box, "tolist") else box
            out.append((poly, str(text), float(score)))
        except Exception:  # noqa: BLE001 — tolerate odd rows
            continue
    return out


def _paint_black(frame, poly, cv2, np):
    """Fill the polygon region with black, in place, on the ORIGINAL-dtype frame."""
    pts = np.array(poly, dtype=np.int32).reshape((-1, 1, 2))
    # Black = the array minimum semantics: 0 for unsigned, min for signed.
    fill = 0
    if frame.ndim == 2:
        cv2.fillPoly(frame, [pts], fill)
    else:
        cv2.fillPoly(frame, [pts], (fill, fill, fill))


def _mark_uncompressed_if_needed(ds):
    """If the file_meta declared a compressed transfer syntax, switch it to
    Explicit VR Little Endian — we just wrote raw uncompressed PixelData."""
    from pydicom.uid import ExplicitVRLittleEndian
    ts = getattr(ds.file_meta, "TransferSyntaxUID", None)
    if ts is not None and getattr(ts, "is_compressed", False):
        ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
