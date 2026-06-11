"""Recursive folder bulk-ingest pipeline (the edge data plane's first stage).

For each study found under a folder:
  1. group files by real StudyInstanceUID,
  2. register it in edge state (alias ids allocated once, reused on resume),
  3. anonymise each file locally (shared.anonymise), vault the PHI locally,
  4. run a MANDATORY, BLOCKING strict PHI gate on the de-identified output —
     a study with any residual PHI is marked failed and never forwarded,
  5. write de-identified bytes to the staging dir and advance to 'anonymised'.

Routing metadata sent onward is Modality / BodyPartExamined only — StudyDescription
is NOT forwarded (it routinely contains PHI in the wild; Option-1 routing uses
Modality/BodyPart). The forward loop (Unit 8) picks up 'anonymised' studies.
"""

import logging
import os
from dataclasses import dataclass

import pydicom

# Tolerate vendor malformed private tags (must be set in every dcmread process).
pydicom.config.convert_wrong_length_to_UN = True

from shared.anonymise import anonymise  # noqa: E402
from shared.validation import assess_phi_tags  # noqa: E402

from .keymgr import hmac_study_key  # noqa: E402
from .state import EdgeState, EdgeStatus  # noqa: E402
from .vault import EdgeVault  # noqa: E402

logger = logging.getLogger(__name__)

# Statuses past which a study is already handled — skip re-anonymising.
_DONE_OR_BEYOND = frozenset({
    EdgeStatus.ANONYMISED, EdgeStatus.FORWARDING, EdgeStatus.FORWARDED,
    EdgeStatus.RESULT_PENDING, EdgeStatus.DELIVERED, EdgeStatus.FAILED,
})


@dataclass
class IngestSummary:
    studies_ingested: int = 0
    studies_skipped: int = 0
    studies_failed: int = 0
    files_anonymised: int = 0
    files_skipped: int = 0


@dataclass
class _StudyMeta:
    modality: str | None = None
    body_part: str | None = None


def _read_header(path: str):
    """Read a DICOM header (no pixels). Returns the dataset or None if not DICOM."""
    try:
        return pydicom.dcmread(path, stop_before_pixels=True, force=True)
    except Exception:
        return None


def scan_studies(folder: str, recursive: bool = True) -> dict[str, list[str]]:
    """Walk ``folder`` and group DICOM file paths by real StudyInstanceUID.

    Files that don't parse or lack a StudyInstanceUID are skipped.
    """
    groups: dict[str, list[str]] = {}
    if recursive:
        walker = (os.path.join(r, f) for r, _, fs in os.walk(folder) for f in fs)
    else:
        walker = (os.path.join(folder, f) for f in os.listdir(folder)
                  if os.path.isfile(os.path.join(folder, f)))
    for path in walker:
        ds = _read_header(path)
        suid = getattr(ds, "StudyInstanceUID", None) if ds is not None else None
        if not suid:
            continue
        groups.setdefault(str(suid), []).append(path)
    return groups


class Ingestor:
    def __init__(
        self,
        *,
        org_id: str,
        vault: EdgeVault,
        state: EdgeState,
        master_key: bytes,
        staging_dir: str,
        profile_config: dict[str, str] | None = None,
        base_profile: str | None = None,
        date_offset_days: int = 0,
    ):
        self._org_id = org_id
        self._vault = vault
        self._state = state
        self._master = master_key
        self._staging_dir = staging_dir
        self._profile_config = profile_config or {}
        self._base_profile = base_profile
        self._date_offset = date_offset_days

    def staging_path(self, alias_id: str) -> str:
        return os.path.join(self._staging_dir, alias_id)

    def ingest_folder(self, folder: str, recursive: bool = True) -> IngestSummary:
        summary = IngestSummary()
        groups = scan_studies(folder, recursive)
        for study_uid, paths in groups.items():
            self._process_study(study_uid, paths, summary)
        return summary

    def _meta(self, paths: list[str]) -> _StudyMeta:
        for p in paths:
            ds = _read_header(p)
            if ds is not None:
                return _StudyMeta(
                    modality=str(getattr(ds, "Modality", "") or "") or None,
                    body_part=str(getattr(ds, "BodyPartExamined", "") or "") or None,
                )
        return _StudyMeta()

    def _process_study(self, study_uid: str, paths: list[str], summary: IngestSummary) -> None:
        """Folder-ingest adapter: read each path → bytes, then share the core."""
        meta = self._meta(paths)
        blobs: list[bytes] = []
        for path in paths:
            try:
                with open(path, "rb") as fh:
                    blobs.append(fh.read())
            except Exception:
                logger.exception("ingest: failed to read %s — skipping file", path)
                summary.files_skipped += 1
        if not blobs:
            # Nothing readable — register + fail so the study is visible, not silent.
            self.ingest_study_bytes(study_uid, [], meta, summary)
            return
        self.ingest_study_bytes(study_uid, blobs, meta, summary)

    def ingest_study_bytes(
        self,
        study_uid: str,
        blobs: list[bytes],
        meta: _StudyMeta,
        summary: IngestSummary | None = None,
    ) -> IngestSummary:
        """Anonymise + vault + gate + stage one study from in-memory byte blobs.

        The single per-study core shared by folder ingest and the C-STORE SCP
        receiver. Idempotent via register_study (alias allocated once) + the
        CAS claim: a study already past PENDING is skipped, so a re-pushed or
        re-ingested study is never double-processed.
        """
        summary = summary if summary is not None else IngestSummary()
        study_key = hmac_study_key(self._master, study_uid)
        # study_description deliberately NOT captured/forwarded (PHI risk).
        row = self._state.register_study(
            study_key, self._org_id, modality=meta.modality, body_part=meta.body_part,
        )

        if row["status"] in _DONE_OR_BEYOND:
            summary.studies_skipped += 1
            return summary

        # Claim pending → anonymising (CAS). If we don't win, another run handled it.
        if not self._state.transition(study_key, EdgeStatus.PENDING, EdgeStatus.ANONYMISING):
            summary.studies_skipped += 1
            return summary

        alias_id = row["alias_id"]
        alias_study_uid = row["alias_study_uid"]
        self._state.set_file_count(study_key, len(blobs))
        out_dir = self.staging_path(alias_id)
        os.makedirs(out_dir, exist_ok=True)

        phi_stored = False
        for i, raw in enumerate(blobs):
            try:
                anon_bytes, phi = anonymise(
                    raw, alias_id, alias_study_uid,
                    self._profile_config, self._base_profile, self._date_offset,
                )
            except Exception:
                logger.exception(
                    "ingest: failed to anonymise instance %d of alias=%s — skipping", i, alias_id,
                )
                summary.files_skipped += 1
                continue

            # Vault PHI once per study (phi includes the real StudyInstanceUID).
            if not phi_stored:
                self._vault.store(alias_id, self._org_id, phi)
                phi_stored = True

            # ── MANDATORY blocking PHI gate ──────────────────────────────────
            # `violations` = real PS3.15 PHI. The intentional DICOM_PLATFORM alias
            # block shows up only in private_tag_groups, not violations.
            assessment = assess_phi_tags(anon_bytes, strict=True)
            if assessment.violations:
                logger.error(
                    "ingest: PHI gate FAILED for study alias=%s — residual %s; not forwarding",
                    alias_id, assessment.violations,
                )
                self._state.mark_failed(study_key, f"residual PHI: {assessment.violations}")
                summary.studies_failed += 1
                return summary

            with open(os.path.join(out_dir, f"{i}.dcm"), "wb") as out:
                out.write(anon_bytes)
            self._state.inc_files_anonymised(study_key)
            summary.files_anonymised += 1

        if not phi_stored:
            # No file was anonymisable — fail the study rather than forward nothing.
            self._state.mark_failed(study_key, "no anonymisable files")
            summary.studies_failed += 1
            return summary

        self._state.transition(study_key, EdgeStatus.ANONYMISING, EdgeStatus.ANONYMISED)
        summary.studies_ingested += 1
        logger.info("ingest: study alias=%s anonymised (%d files)", alias_id, len(blobs))
        return summary
