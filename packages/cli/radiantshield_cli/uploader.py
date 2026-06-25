"""Upload an anonymised study to the platform dashboard.

Takes a :class:`~radiantshield_cli.pipeline.StudyResult` (PHI already stripped and
the original stored in the local ledger) and pushes the two things the platform
is allowed to see: the anonymised ZIP and a status event. Nothing here touches
PHI — that stayed in the edge ledger.
"""

from __future__ import annotations

import shutil
import tempfile
import zipfile
from pathlib import Path

from .api import GatewayClient
from .pipeline import StudyResult


def build_zip(result: StudyResult, dest: Path) -> None:
    """Write the anonymised instances into a ZIP file at dest.

    Reads from the on-disk paths in result.files — never holds all anonymised
    bytes in RAM simultaneously. ZIP_STORED: no compression — DICOM is already
    compressed/uncompressible, and compression would add CPU with no size benefit.
    """
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_STORED) as zf:
        for name, path in result.files:
            zf.write(path, arcname=name)


def upload_study(client: GatewayClient, result: StudyResult, *, status: str = "anonymised") -> None:
    """Upload the anonymised ZIP, then report the study's status to the dashboard.

    PHI safety: if PS3.15 validation found residual PHI (``not result.clean``),
    the files are **never** uploaded — we report ``blocked`` (status only) so the
    operator sees the failure but no PHI reaches the platform.

    On the clean path, the ZIP lands first so that by the time the status flips to
    ``anonymised`` the files are already viewable/downloadable.
    """
    # Non-PHI provenance/audit surfaced on the dashboard (never PHI values).
    meta = {
        "source_ae": result.source_ae,
        "profile": result.profile_name or None,
        "compliance_codes": result.compliance_codes or None,
        # Burnt-in pixel redaction audit — a count, never any content.
        "pixel_pass_ran": result.pixel_pass_ran,
        "pixel_regions_redacted": result.pixel_regions_redacted,
    }
    if not result.clean:
        client.report_status({
            "alias_id": result.alias_id,
            "alias_study_uid": result.alias_study_uid,
            "status": "blocked",
            "files_received": result.file_count,
            "sha256_anonymised": None,
            "modality": result.modality,
            **meta,
        })
        return

    # delete=False so the file can be re-opened by upload_anonymised on Windows
    # (Windows locks NamedTemporaryFile while it's open). Manual unlink after upload.
    tmp = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
    zip_path = Path(tmp.name)
    tmp.close()
    try:
        build_zip(result, zip_path)
        client.upload_anonymised(result.alias_id, zip_path)
    finally:
        zip_path.unlink(missing_ok=True)
        # anon_dir cleanup is intentionally NOT done here — the forwarder still
        # needs to read result.files after upload returns. Caller is responsible
        # for calling cleanup_anon_dir(result) once forwarding is complete.
    client.report_status({
        "alias_id": result.alias_id,
        "alias_study_uid": result.alias_study_uid,
        "status": status,
        "files_received": result.file_count,
        "sha256_anonymised": result.sha256_anonymised,
        "modality": result.modality,
        **meta,
    })


def cleanup_anon_dir(result: StudyResult) -> None:
    """Delete the on-disk anonymised files for a study.

    Called by the agent AFTER forwarding is complete (or skipped), so the
    forwarder can still read result.files between upload and forward.
    """
    if result.anon_dir is not None:
        shutil.rmtree(result.anon_dir, ignore_errors=True)
        result.anon_dir = None
