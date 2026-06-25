"""Re-identify AI results locally and return them to the hospital PACS (Phase 2).

An AI result (SR / SEG / GSPS) returns carrying the **anonymised** StudyInstanceUID
(``alias_study_uid``). The edge:
  1. looks up the original PHI in the **local** ledger by that UID,
  2. re-injects it (``reidentify_dicom``),
  3. C-STOREs the re-identified result to the hospital PACS.

Re-identification can only happen at the edge now — the PHI vault lives here.
"""

from __future__ import annotations

import io
import logging

import pydicom
from radiantshield_anonymiser import reidentify_dicom

from . import dicom_send
from .config import Config
from .ledger import Ledger, LedgerNotFound

logger = logging.getLogger(__name__)


def reidentify_and_return(
    cfg: Config,
    ledger: Ledger,
    result_files: list[bytes],
    *,
    per_study: dict[str, bool] | None = None,
) -> tuple[int, int]:
    """Re-identify result instances and C-STORE them to the hospital PACS.

    Returns ``(delivered, failed)`` instance counts. Each result is matched to a
    patient via its StudyInstanceUID (the anonymised ``alias_study_uid``).

    If ``per_study`` is provided, it is populated as ``{study_uid: delivered_ok}``
    so the caller can report per-study outcomes (e.g. the live-display stepper)
    rather than collapsing a mixed batch to a single pass/fail. A study is True
    only if every one of its instances re-identified AND the C-STORE succeeded.
    """
    if not (cfg.pacs_host and cfg.pacs_port and cfg.pacs_ae):
        logger.error("Cannot return results — hospital PACS not configured")
        return 0, len(result_files)

    reid: list[pydicom.Dataset] = []
    reid_uids: list[str] = []                # study_uid per entry in `reid`
    failed = 0
    seen_uids: set[str] = set()              # every study_uid encountered
    bad_uids: set[str] = set()               # study_uids with any failed instance
    _warned_uids: set[str] = set()           # deduplicate per-study warnings
    for raw in result_files:
        try:
            ds = pydicom.dcmread(io.BytesIO(raw), stop_before_pixels=True)
            study_uid = str(ds.StudyInstanceUID)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Result not parseable / no StudyInstanceUID: %s", exc)
            failed += 1
            continue
        seen_uids.add(study_uid)
        try:
            phi = ledger.lookup_by_study_uid(cfg.org_id, study_uid)
        except LedgerNotFound:
            if study_uid not in _warned_uids:
                _warned_uids.add(study_uid)
                logger.warning("No ledger entry for result study …%s — cannot re-identify "
                               "(was it anonymised on this box?)", study_uid[-16:])
            failed += 1
            bad_uids.add(study_uid)
            continue
        try:
            reid.append(pydicom.dcmread(io.BytesIO(reidentify_dicom(raw, phi))))
            reid_uids.append(study_uid)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Re-identification failed for %s: %s", study_uid, exc)
            failed += 1
            bad_uids.add(study_uid)

    def _record_per_study(send_ok: bool) -> None:
        if per_study is None:
            return
        for uid in seen_uids:
            # delivered only if the study had no failed instance AND the send went out
            per_study[uid] = send_ok and uid not in bad_uids

    if not reid:
        _record_per_study(False)
        return 0, failed

    res = dicom_send.send_datasets(
        reid, host=cfg.pacs_host, port=cfg.pacs_port,
        called_ae=cfg.pacs_ae, calling_ae=cfg.edge_ae,
    )
    if res.ok:
        logger.info("Returned %d re-identified result(s) to hospital PACS", res.files_sent)
        _record_per_study(True)
        return res.files_sent, failed
    logger.error("Return-to-PACS C-STORE failed: %s", res.error)
    _record_per_study(False)
    return 0, failed + len(reid)
