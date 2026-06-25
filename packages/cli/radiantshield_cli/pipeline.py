"""Edge anonymisation pipeline — the heart of the edge proxy.

For one study (a set of raw DICOM instances for the same patient) this:
  1. generates per-study aliases (alias_id, alias_study_uid, date_offset),
  2. anonymises each instance with the configured profile,
  3. validates each result is PS3.15-clean (``validate_phi_removed``),
  4. stores the original PHI in the **local** encrypted ledger keyed by alias_id,
  5. returns the anonymised bytes + status metadata to upload to the platform.

Raw PHI is read, scrubbed, and the only thing that leaves this function is
anonymised bytes + a hash. The PHI map goes to the local ledger and nowhere else.
Mirrors the platform anon_engine's per-study logic (one alias_study_uid + one
date_offset shared across files; fresh SOP UID per file; PHI taken from the first
file as all instances share a patient).
"""

from __future__ import annotations

import hashlib
import io
import logging
import random
import shutil
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import pydicom
from pydicom.uid import generate_uid
from radiantshield_anonymiser import (
    anonymise,
    compliance_codes,
    compute_manifest_hash,
    validate_phi_removed,
)

from .ledger import Ledger
from .profiles import Profile

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class StudyResult:
    alias_id: str
    org_id: str
    # The anonymised study UID — the platform's non-PHI row key for this study.
    alias_study_uid: str = ""
    # (filename, path-to-anonymised-dcm-on-disk) — never bytes in RAM.
    # The temp directory that owns these paths is in `anon_dir`; the uploader
    # must clean it up after the ZIP is built and uploaded.
    files: list[tuple[str, Path]] = field(default_factory=list)
    anon_dir: Path | None = None   # temp dir holding the anonymised .dcm files
    sha256_anonymised: str = ""
    phi_violations: list[str] = field(default_factory=list)
    file_count: int = 0
    modality: str | None = None
    # Non-PHI provenance/audit surfaced to the dashboard (never PHI values).
    source_ae: str | None = None
    profile_name: str = ""
    compliance_codes: list[str] = field(default_factory=list)
    # Burnt-in pixel redaction audit (non-PHI): how many text regions were blacked
    # out across the study, and whether the pass actually ran. -1 frames = skipped.
    pixel_regions_redacted: int = 0
    pixel_pass_ran: bool = False

    @property
    def clean(self) -> bool:
        """True if every anonymised instance passed PS3.15 validation."""
        return not self.phi_violations


# One-time guards: the "OCR unavailable" warning and the "loading models" notice
# each fire at most once, not per file.
_PIXEL_DEPS_WARNED = False
_PIXEL_LOAD_NOTED = False


def _maybe_redact_pixels(anon_bytes: bytes, phi: dict) -> tuple[bytes, bool, int]:
    """Run the optional burnt-in pixel redaction pass on one file.

    Returns (possibly-redacted bytes, did_the_pass_run, regions_redacted). When
    the pixel extra isn't installed (gateway / slim CLI binary), or anything goes
    wrong, the original bytes are returned unchanged and did_the_pass_run=False —
    the study is never dropped over a pixel hiccup.

    Note: the OCR/Presidio models load lazily on the FIRST study (one-time,
    ~1-2 min). A notice is logged just before that load so the gap is explained
    rather than looking like a hang.
    """
    global _PIXEL_DEPS_WARNED, _PIXEL_LOAD_NOTED
    try:
        from radiantshield_anonymiser import pixel_redaction_available, redact_burned_in_phi
    except Exception:  # noqa: BLE001
        if not _PIXEL_DEPS_WARNED:
            _PIXEL_DEPS_WARNED = True
            logger.warning("Burnt-in pixel redaction UNAVAILABLE (import error) — "
                           "PHI burned into image pixels will NOT be removed.")
        return anon_bytes, False, 0
    if not pixel_redaction_available():
        if not _PIXEL_DEPS_WARNED:
            _PIXEL_DEPS_WARNED = True
            logger.warning("Burnt-in pixel redaction UNAVAILABLE (OCR deps not importable) — "
                           "PHI burned into image pixels will NOT be removed. Studies are still "
                           "metadata-anonymised, but a build with the pixel stack is required for "
                           "full anonymisation.")
        return anon_bytes, False, 0
    if not _PIXEL_LOAD_NOTED:
        _PIXEL_LOAD_NOTED = True
        # Only print the "first study is slow" notice on a genuine COLD start —
        # i.e. the agent never warmed up (e.g. verbose mode / no live display).
        # If warmup already ran or is running, the agent owns that messaging, so
        # this would be a duplicate/misleading "~1-2 min" line.
        try:
            from radiantshield_anonymiser import (
                pixel_redaction_is_warm, pixel_redaction_warmup_in_progress,
            )
            suppress = pixel_redaction_is_warm() or pixel_redaction_warmup_in_progress()
        except Exception:  # noqa: BLE001
            suppress = False
        if not suppress:
            logger.info("First study: loading burnt-in redaction models (OCR + PII) — "
                        "one-time, this can take ~1-2 min...")
    try:
        res = redact_burned_in_phi(anon_bytes, phi)
    except Exception:  # noqa: BLE001 — fail-safe: keep metadata-only output
        logger.debug("Burnt-in pixel redaction raised; keeping metadata-only output",
                     exc_info=True)
        return anon_bytes, False, 0
    if res.skipped_reason:
        # A one-line notice (no traceback). The module latches OCR-init failures
        # so this won't repeat noisily per file.
        logger.info("Pixel redaction skipped: %s", res.skipped_reason)
        return anon_bytes, False, 0
    if res.redacted and res.new_bytes is not None:
        # Per-file pixel log suppressed — the display shows a study-level summary.
        logger.debug("Pixel redaction: blacked out %d burnt-in region(s)", res.regions_redacted)
        return res.new_bytes, True, res.regions_redacted
    return anon_bytes, True, 0


def anonymise_study(
    raw_paths: list[Path],
    *,
    profile: Profile,
    ledger: Ledger,
    org_id: str,
    source_ae: str | None = None,
    progress_callback: Callable[[int, int], None] | None = None,
) -> StudyResult:
    """Anonymise one study locally and persist its PHI to the edge ledger.

    Accepts paths to raw DICOM files on disk (written there by the C-STORE SCP
    or the bulk importer). Anonymised output is written to a fresh temp directory
    one file at a time so peak RAM is ~1 file rather than the whole study.

    Returns a :class:`StudyResult` whose ``files`` are paths to PHI-free DICOMs
    on disk. The caller (uploader) must clean up ``result.anon_dir`` after the
    ZIP is built and uploaded.
    """
    alias_id = str(uuid.uuid4())
    alias_study_uid = generate_uid()
    date_offset_days = random.randint(-180, 180)

    phi_first: dict | None = None
    pairs: list[tuple[str, str]] = []
    out_files: list[tuple[str, Path]] = []
    violations: set[str] = set()
    modality: str | None = None
    pixel_regions = 0
    pixel_ran = False

    anon_dir = Path(tempfile.mkdtemp(prefix="rs_anon_"))
    try:
        for raw_path in raw_paths:
            raw = raw_path.read_bytes()
            anon_bytes, phi = anonymise(
                raw,
                alias_patient_id=alias_id,
                alias_study_uid=alias_study_uid,
                profile_config=profile.tag_actions,
                base_profile=profile.base_profile,
                date_offset_days=date_offset_days,
            )
            if phi_first is None:
                phi_first = phi

            # Burnt-in pixel PHI redaction — fail-safe, never drops the study.
            anon_bytes, ran, n = _maybe_redact_pixels(anon_bytes, phi)
            pixel_ran = pixel_ran or ran
            pixel_regions += n

            for v in validate_phi_removed(anon_bytes):
                violations.add(v)
            ds = pydicom.dcmread(io.BytesIO(anon_bytes), stop_before_pixels=True)
            sop = str(ds.SOPInstanceUID)
            if modality is None:
                modality = str(getattr(ds, "Modality", "") or "") or None
            pairs.append((sop, hashlib.sha256(anon_bytes).hexdigest()))

            # Write anonymised bytes to disk immediately — don't accumulate in RAM.
            dest = anon_dir / f"{sop}.dcm"
            dest.write_bytes(anon_bytes)
            out_files.append((f"{sop}.dcm", dest))
            del anon_bytes  # explicit release; the GC will collect, but this signals intent

            if progress_callback is not None:
                try:
                    progress_callback(len(out_files), len(raw_paths))
                except Exception:  # noqa: BLE001 — progress is best-effort
                    pass
    except Exception:
        shutil.rmtree(anon_dir, ignore_errors=True)
        raise

    # Persist PHI locally (idempotent). PHI from the first file — all share a
    # patient. alias_study_uid is indexed so returning AI results re-identify.
    ledger.store(alias_id, org_id, phi_first or {}, alias_study_uid=alias_study_uid)

    result = StudyResult(
        alias_id=alias_id,
        org_id=org_id,
        alias_study_uid=alias_study_uid,
        files=out_files,
        anon_dir=anon_dir,
        sha256_anonymised=compute_manifest_hash(pairs),
        phi_violations=sorted(violations),
        file_count=len(out_files),
        modality=modality,
        source_ae=source_ae,
        profile_name=profile.name,
        compliance_codes=compliance_codes(profile.tag_actions, profile.base_profile),
        pixel_regions_redacted=pixel_regions,
        pixel_pass_ran=pixel_ran,
    )
    if not result.clean:
        logger.warning(
            "Study alias_id=%s has %d residual PHI tag(s) after anonymisation: %s",
            alias_id, len(result.phi_violations), result.phi_violations,
        )
    return result
