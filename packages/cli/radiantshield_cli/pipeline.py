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
import uuid
from dataclasses import dataclass, field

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
    # (filename, anonymised bytes) — filename is "<anon_sop_uid>.dcm"
    files: list[tuple[str, bytes]] = field(default_factory=list)
    sha256_anonymised: str = ""
    phi_violations: list[str] = field(default_factory=list)
    file_count: int = 0
    modality: str | None = None
    # Non-PHI provenance/audit surfaced to the dashboard (never PHI values).
    source_ae: str | None = None
    profile_name: str = ""
    compliance_codes: list[str] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        """True if every anonymised instance passed PS3.15 validation."""
        return not self.phi_violations


def anonymise_study(
    raw_files: list[bytes],
    *,
    profile: Profile,
    ledger: Ledger,
    org_id: str,
    source_ae: str | None = None,
) -> StudyResult:
    """Anonymise one study locally and persist its PHI to the edge ledger.

    Returns a :class:`StudyResult` whose ``files`` are PHI-free and safe to upload
    to the platform. The original PHI is stored only in ``ledger`` under
    ``alias_id``.
    """
    alias_id = str(uuid.uuid4())
    alias_study_uid = generate_uid()
    date_offset_days = random.randint(-180, 180)

    phi_first: dict | None = None
    pairs: list[tuple[str, str]] = []
    out_files: list[tuple[str, bytes]] = []
    violations: set[str] = set()
    modality: str | None = None

    for raw in raw_files:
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
        for v in validate_phi_removed(anon_bytes):
            violations.add(v)
        ds = pydicom.dcmread(io.BytesIO(anon_bytes), stop_before_pixels=True)
        sop = str(ds.SOPInstanceUID)
        if modality is None:
            modality = str(getattr(ds, "Modality", "") or "") or None
        pairs.append((sop, hashlib.sha256(anon_bytes).hexdigest()))
        out_files.append((f"{sop}.dcm", anon_bytes))

    # Persist PHI locally (idempotent). PHI from the first file — all share a
    # patient. alias_study_uid is indexed so returning AI results re-identify.
    ledger.store(alias_id, org_id, phi_first or {}, alias_study_uid=alias_study_uid)

    result = StudyResult(
        alias_id=alias_id,
        org_id=org_id,
        alias_study_uid=alias_study_uid,
        files=out_files,
        sha256_anonymised=compute_manifest_hash(pairs),
        phi_violations=sorted(violations),
        file_count=len(out_files),
        modality=modality,
        source_ae=source_ae,
        profile_name=profile.name,
        compliance_codes=compliance_codes(profile.tag_actions, profile.base_profile),
    )
    if not result.clean:
        logger.warning(
            "Study alias_id=%s has %d residual PHI tag(s) after anonymisation: %s",
            alias_id, len(result.phi_violations), result.phi_violations,
        )
    return result
