"""Bulk import orchestration (plan §5.3, §7).

Walks a filesystem tree (migration dump / exported CD / DICOMDIR sibling files)
**and `.zip` archives**, groups instances by ``StudyInstanceUID``, and C-STOREs
each study to the platform's ``DICOM_SCP`` — with a bounded worker pool, rate
limiting, per-study retry/backoff, and a resumable manifest so a 1000-study run
can be killed and ``--resume``-d without re-sending confirmed studies.

Each discovered instance is tracked as a **file reference** (a small dict) rather
than a bare path, so a study can mix loose files and zip members and still resume
cleanly: ``{"path": "/abs/file.dcm"}`` or ``{"zip": "/abs/a.zip", "member": "…"}``.
The original zip on disk is the stable handle — nothing is extracted to temp.
"""

from __future__ import annotations

import io
import logging
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import pydicom

from . import ledger as ledger_mod
from . import pipeline, uploader
from .api import GatewayClient
from .config import Config
from .constants import DEFAULT_RETRY_BACKOFF_SECONDS, DEFAULT_RETRY_MAX
from .manifest import Manifest
from .profiles import load_profiles
from .throttle import run_pool

logger = logging.getLogger(__name__)

# Media Storage Directory Storage — a DICOMDIR index file, not an image.
_DICOMDIR_SOP_CLASS = "1.2.840.10008.1.3.10"

ProgressFn = Callable[[str, dict], None]


# A file reference is a JSON-serialisable dict identifying one DICOM instance,
# either a loose path or a member inside a zip archive.
FileRef = dict


@dataclass(slots=True)
class Discovered:
    studies: dict[str, list[FileRef]] = field(default_factory=dict)
    total_files: int = 0
    skipped: int = 0


def _is_dicomdir(ds: pydicom.Dataset) -> bool:
    sop_class = str(getattr(getattr(ds, "file_meta", None), "MediaStorageSOPClassUID", "") or "")
    return sop_class == _DICOMDIR_SOP_CLASS


def _study_uid_of(ds: pydicom.Dataset, fallback: str) -> str:
    return str(getattr(ds, "StudyInstanceUID", "") or "") or f"file:{fallback}"


def _load_dataset(ref: FileRef, *, header_only: bool = False) -> pydicom.Dataset:
    """Load a pydicom dataset from a file reference (loose path or zip member)."""
    if "zip" in ref:
        with zipfile.ZipFile(ref["zip"]) as zf:
            if header_only:
                with zf.open(ref["member"]) as fh:
                    return pydicom.dcmread(fh, stop_before_pixels=True, force=False)
            return pydicom.dcmread(io.BytesIO(zf.read(ref["member"])))
    return pydicom.dcmread(ref["path"], stop_before_pixels=header_only, force=False)


def _load_bytes(ref: FileRef) -> bytes:
    """Read the raw Part-10 bytes of a file reference (for local anonymisation)."""
    if "zip" in ref:
        with zipfile.ZipFile(ref["zip"]) as zf:
            return zf.read(ref["member"])
    return Path(ref["path"]).read_bytes()


def _discover_zip(zip_path: Path, result: Discovered) -> None:
    """Scan a zip archive for DICOM members and group them into ``result``."""
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError):
        result.skipped += 1
        return
    with zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            try:
                with zf.open(info) as fh:
                    ds = pydicom.dcmread(fh, stop_before_pixels=True, force=False)
            except Exception:
                result.skipped += 1
                continue
            if _is_dicomdir(ds):
                continue
            study_uid = _study_uid_of(ds, info.filename)
            result.studies.setdefault(study_uid, []).append(
                {"zip": str(zip_path), "member": info.filename}
            )
            result.total_files += 1


def discover(source: Path) -> Discovered:
    """Group DICOM instances under ``source`` by StudyInstanceUID.

    Accepts a single file, a directory tree, and/or ``.zip`` archives (whose
    DICOM members are read in place — nothing is extracted to disk). DICOMDIR
    index files and unparseable files are skipped (the latter counted). Instances
    missing a StudyInstanceUID are keyed by ``file:<name>`` so they still import.
    """
    result = Discovered()
    paths = [source] if source.is_file() else sorted(p for p in source.rglob("*") if p.is_file())
    for path in paths:
        if zipfile.is_zipfile(path):
            _discover_zip(path, result)
            continue
        try:
            ds = pydicom.dcmread(str(path), stop_before_pixels=True, force=False)
        except Exception:
            result.skipped += 1
            continue
        if _is_dicomdir(ds):
            continue  # index file; its referenced images are walked separately
        study_uid = _study_uid_of(ds, path.name)
        result.studies.setdefault(study_uid, []).append({"path": str(path)})
        result.total_files += 1
    return result


@dataclass(slots=True)
class ImportSummary:
    job_id: str
    confirmed: int = 0
    failed: int = 0
    skipped_confirmed: int = 0  # already done on a prior run
    files_sent: int = 0
    studies_total: int = 0


def run_import(
    cfg: Config,
    *,
    job_id: str,
    source: Path | None = None,
    resume: bool = False,
    concurrency: int = 4,
    rate_per_min: float = 0.0,
    retry_max: int = DEFAULT_RETRY_MAX,
    dry_run: bool = False,
    progress: ProgressFn | None = None,
) -> ImportSummary:
    """Execute (or resume) a bulk import job.

    On a fresh run, ``source`` is discovered and each study recorded in the
    manifest with its file paths. On ``--resume``, paths come from the manifest
    (no re-discovery needed); confirmed studies are skipped.
    """
    if resume:
        manifest = Manifest.open(cfg.jobs_dir, job_id)
    else:
        if source is None:
            raise ValueError("source is required for a fresh import")
        disc = discover(source)
        manifest = Manifest.create(cfg.jobs_dir, kind="import", job_id=job_id)
        for study_uid, refs in disc.studies.items():
            manifest.add(study_uid, meta={"refs": refs, "files": len(refs)})

    summary = ImportSummary(job_id=job_id)
    all_items = manifest.items()
    summary.studies_total = len(all_items)
    pending = [it for it in all_items if it.state != "confirmed"]
    summary.skipped_confirmed = summary.studies_total - len(pending)

    if dry_run:
        if progress:
            progress("dry_run", {"studies": summary.studies_total, "pending": len(pending)})
        manifest.close()
        return summary

    # Edge resources opened once: the local PHI ledger, the configured profile,
    # and the gateway client for uploading anonymised studies.
    led = ledger_mod.open_ledger(cfg)
    profile = load_profiles(cfg.profiles_path).default()
    client = GatewayClient(cfg)

    def worker(item) -> pipeline.StudyResult | None:
        raw_paths: list[Path] = []
        # Temp files created for zip members — cleaned up after processing.
        tmp_extracted: list[Path] = []
        for ref in item.meta.get("refs", []):
            if "zip" in ref:
                # Extract zip member to a temp file so pipeline receives a Path.
                try:
                    with zipfile.ZipFile(ref["zip"]) as zf:
                        data = zf.read(ref["member"])
                    import tempfile as _tmp
                    t = _tmp.NamedTemporaryFile(suffix=".dcm", delete=False)
                    tmp_path = Path(t.name)
                    t.close()
                    tmp_path.write_bytes(data)
                    raw_paths.append(tmp_path)
                    tmp_extracted.append(tmp_path)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Cannot extract zip member %s: %s", ref, exc)
            else:
                p = Path(ref["path"])
                if p.exists():
                    raw_paths.append(p)
                else:
                    logger.warning("Cannot read %s: file not found", ref)
        if not raw_paths:
            manifest.set_state(item.key, "failed", error="no readable files", bump_attempt=True)
            return None

        try:
            last_err: str | None = None
            for attempt in range(1, retry_max + 1):
                try:
                    # Anonymise locally → PHI to the local ledger → upload PHI-free study.
                    result = pipeline.anonymise_study(
                        raw_paths, profile=profile, ledger=led, org_id=cfg.org_id,
                    )
                    uploader.upload_study(client, result)
                    if result.clean:
                        manifest.set_state(item.key, "confirmed", bump_attempt=True,
                                           meta={"alias_id": result.alias_id, "files": result.file_count})
                        return result
                    # Residual PHI: uploader reported 'blocked' and sent NO files.
                    manifest.set_state(item.key, "failed", bump_attempt=True,
                                       error=f"residual PHI: {result.phi_violations}",
                                       meta={"alias_id": result.alias_id})
                    return None
                except Exception as exc:  # noqa: BLE001
                    last_err = str(exc)
                    manifest.set_state(item.key, "failed", error=last_err, bump_attempt=True)
                    if attempt < retry_max:
                        time.sleep(DEFAULT_RETRY_BACKOFF_SECONDS * attempt)
            return None
        finally:
            for p in tmp_extracted:
                p.unlink(missing_ok=True)

    def on_done(item, result, err) -> None:
        if progress:
            progress("study_done", {
                "key": item.key,
                "ok": bool(result),
                "error": str(err) if err else None,
            })

    try:
        results = run_pool(
            pending, worker, concurrency=concurrency, rate_per_min=rate_per_min, on_done=on_done,
        )
    finally:
        client.close()

    for _item, result, _err in results:
        if result:
            summary.confirmed += 1
            summary.files_sent += result.file_count
        else:
            summary.failed += 1

    manifest.close()
    return summary
