"""Local folder watcher — the 'local upload' input source.

The PACS path receives studies via C-STORE (see :mod:`agent`). This is its
counterpart for sites that have no PACS push: the operator drops DICOM files (or
``.zip`` archives) into a watched folder and this loop anonymises + uploads each
study, exactly like the agent, but sourced from the filesystem.

It reuses the bulk-importer's discovery and the shared anonymise→upload pipeline,
so a watched study is handled identically to a C-STORE'd or bulk-imported one.
PHI stays in the local ledger; only the PHI-free study leaves the box.

Studies are de-duplicated by StudyInstanceUID via a small on-disk state file, so
files left in the folder are not re-processed across scans or restarts. A study
is only picked up once its files have been quiet for ``settle`` seconds, so a
batch still being copied in isn't anonymised half-written.
"""

from __future__ import annotations

import json
import logging
import time
import zipfile
from pathlib import Path

from . import ledger as ledger_mod
from . import pipeline, uploader
from .api import GatewayClient
from .config import Config
from .importer import _load_bytes, discover
from .profiles import load_profiles

logger = logging.getLogger(__name__)

_DEFAULT_INTERVAL = 5.0   # seconds between folder scans
_DEFAULT_SETTLE = 5.0     # a study's files must be this quiet before processing


def _state_path(cfg: Config) -> Path:
    return cfg.home / "watch_state.json"


def _load_processed(cfg: Config) -> set[str]:
    try:
        return set(json.loads(_state_path(cfg).read_text()))
    except (OSError, ValueError):
        return set()


def _save_processed(cfg: Config, processed: set[str]) -> None:
    try:
        _state_path(cfg).write_text(json.dumps(sorted(processed)))
    except OSError as exc:  # non-fatal: at worst we re-process after a restart
        logger.warning("could not persist watch state: %s", exc)


def _ref_mtime(ref: dict) -> float:
    """Newest mtime backing a discovered file reference (loose path or zip)."""
    target = ref.get("zip") or ref.get("path")
    try:
        return Path(target).stat().st_mtime
    except OSError:
        return 0.0


def _study_is_settled(refs: list[dict], settle: float, now: float) -> bool:
    """True once every file backing the study has been quiet for ``settle`` s."""
    return all(now - _ref_mtime(r) >= settle for r in refs)


def run_watch(
    cfg: Config,
    *,
    interval: float = _DEFAULT_INTERVAL,
    settle: float = _DEFAULT_SETTLE,
    verbose: bool = False,
) -> None:
    """Watch ``cfg.watch_folder`` and anonymise+upload studies dropped into it.

    Blocks until Ctrl-C. New studies (by StudyInstanceUID) are processed once
    their files have settled; already-processed studies are skipped.
    """
    if not cfg.watch_folder:
        raise ValueError("input_source is 'local' but no watch_folder is configured")

    folder = Path(cfg.watch_folder).expanduser()
    folder.mkdir(parents=True, exist_ok=True)

    processed = _load_processed(cfg)
    led = ledger_mod.open_ledger(cfg)
    profile = load_profiles(cfg.profiles_path).default()

    logger.info(
        "watching %s  ·  org=%s  ·  cli=%s  ·  %d study(ies) already processed",
        folder, cfg.org_id, cfg.cli_name or "?", len(processed),
    )

    with GatewayClient(cfg) as client:
        try:
            while True:
                _scan_once(cfg, folder, processed, led, profile, client, settle)
                time.sleep(interval)
        except KeyboardInterrupt:
            logger.info("stopped — processed %d study(ies) this session", len(processed))


def _scan_once(cfg, folder, processed, led, profile, client, settle) -> None:
    try:
        disc = discover(folder)
    except Exception as exc:  # noqa: BLE001 — a bad file shouldn't kill the loop
        logger.warning("scan failed: %s", exc)
        return

    now = time.time()
    for study_uid, refs in disc.studies.items():
        if study_uid in processed:
            continue
        if not _study_is_settled(refs, settle, now):
            continue  # still being written — try again next scan

        raw_files: list[bytes] = []
        for ref in refs:
            try:
                raw_files.append(_load_bytes(ref))
            except (OSError, zipfile.BadZipFile) as exc:
                logger.warning("cannot read %s: %s", ref, exc)
        if not raw_files:
            continue

        try:
            result = pipeline.anonymise_study(
                raw_files, profile=profile, ledger=led, org_id=cfg.org_id, source_ae=None,
            )
            uploader.upload_study(client, result)
        except Exception as exc:  # noqa: BLE001 — log and retry on a later scan
            logger.error("failed to process study %s: %s", study_uid, exc)
            continue

        processed.add(study_uid)
        _save_processed(cfg, processed)
        logger.info(
            "anonymised %d file(s) → %s%s",
            result.file_count, result.alias_id,
            "" if result.clean else "  [BLOCKED: residual PHI]",
        )
