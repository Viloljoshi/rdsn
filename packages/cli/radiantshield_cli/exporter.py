"""Bulk export orchestration (plan §6).

Edge-initiated and firewall-friendly: every connection originates inside the
hospital (edge → gateway over HTTPS, edge → PACS over DICOM). No platform change
and no inbound reachability required.

Two modes:
* ``download`` — pull each completed study's ZIP to disk (offline AI / archival).
* ``to-pacs`` — download then C-STORE each instance to the hospital PACS.

Both enumerate via ``GET /studies`` paging, filter by status + a ``--since``
cutoff, and track progress in a resumable manifest.
"""

from __future__ import annotations

import io
import logging
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import pydicom

from . import dicom_send
from .api import GatewayClient
from .config import Config
from .constants import DEFAULT_RETRY_BACKOFF_SECONDS, DEFAULT_RETRY_MAX, EXPORTABLE_STATUSES
from .manifest import Manifest
from .throttle import run_pool

logger = logging.getLogger(__name__)

ProgressFn = Callable[[str, dict], None]


@dataclass(slots=True)
class ExportSummary:
    job_id: str
    confirmed: int = 0
    failed: int = 0
    skipped_confirmed: int = 0
    studies_total: int = 0


def _select_studies(
    client: GatewayClient, *, status: str | None, since: str | None
) -> list[dict]:
    """Enumerate exportable studies, filtered by status + ``since`` cutoff."""
    wanted = {status} if status else EXPORTABLE_STATUSES
    out: list[dict] = []
    for s in client.iter_studies(status=status):
        st = s.get("status")
        if st not in wanted:
            continue
        if not s.get("alias_id"):
            continue
        if since and (s.get("created_at") or "") < since:
            continue
        out.append(s)
    return out


def _download_zip(client: GatewayClient, alias_id: str, status: str, dest: Path) -> int:
    """Download the appropriate ZIP for a study's status."""
    if status in ("restored",):
        return client.download_restored(alias_id, str(dest))
    # anonymised / delivered / ai_* expose the anonymised (or processed) ZIP via
    # the anonymised endpoint.
    return client.download_anonymised(alias_id, str(dest))


def _unzip_dicom(zip_path: Path) -> list[pydicom.Dataset]:
    datasets: list[pydicom.Dataset] = []
    with zipfile.ZipFile(zip_path) as zf:
        for name in zf.namelist():
            if name.endswith("/"):
                continue
            raw = zf.read(name)
            try:
                datasets.append(pydicom.dcmread(io.BytesIO(raw)))
            except Exception:  # noqa: BLE001
                logger.debug("Skipping non-DICOM zip entry %s", name)
    return datasets


def run_export(
    cfg: Config,
    *,
    job_id: str,
    mode: str,  # "download" | "to-pacs"
    status: str | None = None,
    since: str | None = None,
    out_dir: Path | None = None,
    resume: bool = False,
    concurrency: int = 4,
    rate_per_min: float = 0.0,
    retry_max: int = DEFAULT_RETRY_MAX,
    progress: ProgressFn | None = None,
) -> ExportSummary:
    if mode not in ("download", "to-pacs"):
        raise ValueError(f"Unknown export mode {mode!r}")
    if mode == "to-pacs" and not (cfg.pacs_host and cfg.pacs_port and cfg.pacs_ae):
        raise ValueError("Hospital PACS not configured (pacs_host/pacs_port/pacs_ae) — run `rs init`")
    if mode == "download":
        out_dir = out_dir or Path.cwd() / f"rs-export-{job_id}"
        out_dir.mkdir(parents=True, exist_ok=True)

    client = GatewayClient(cfg)
    summary = ExportSummary(job_id=job_id)

    try:
        if resume:
            manifest = Manifest.open(cfg.jobs_dir, job_id)
        else:
            manifest = Manifest.create(cfg.jobs_dir, kind=f"export-{mode}", job_id=job_id)
            for s in _select_studies(client, status=status, since=since):
                manifest.add(s["alias_id"], meta={"status": s["status"], "created_at": s.get("created_at")})

        all_items = manifest.items()
        summary.studies_total = len(all_items)
        pending = [it for it in all_items if it.state != "confirmed"]
        summary.skipped_confirmed = summary.studies_total - len(pending)

        def worker(item) -> bool:
            alias = item.key
            st = item.meta.get("status", status or "anonymised")
            last_err: str | None = None
            for attempt in range(1, retry_max + 1):
                try:
                    if mode == "download":
                        dest = out_dir / f"{alias}.zip"  # type: ignore[operator]
                        size = _download_zip(client, alias, st, dest)
                        manifest.set_state(alias, "confirmed", bump_attempt=True,
                                           meta={"bytes": size, "path": str(dest)})
                        return True
                    # to-pacs: download to temp, unzip, C-STORE to hospital PACS
                    with tempfile.NamedTemporaryFile(suffix=".zip", delete=True) as tmp:
                        _download_zip(client, alias, st, Path(tmp.name))
                        datasets = _unzip_dicom(Path(tmp.name))
                    if not datasets:
                        last_err = "no DICOM in downloaded ZIP"
                    else:
                        res = dicom_send.send_datasets(
                            datasets,
                            host=cfg.pacs_host,        # type: ignore[arg-type]
                            port=cfg.pacs_port,        # type: ignore[arg-type]
                            called_ae=cfg.pacs_ae,     # type: ignore[arg-type]
                            calling_ae=cfg.edge_ae,
                        )
                        if res.ok:
                            manifest.set_state(alias, "confirmed", bump_attempt=True,
                                               meta={"files_sent": res.files_sent})
                            return True
                        last_err = res.error
                except Exception as exc:  # noqa: BLE001
                    last_err = str(exc)
                manifest.set_state(alias, "failed", error=last_err, bump_attempt=True)
                if attempt < retry_max:
                    time.sleep(DEFAULT_RETRY_BACKOFF_SECONDS * attempt)
            return False

        def on_done(item, result, err) -> None:
            if progress:
                progress("study_done", {"key": item.key, "ok": bool(result), "error": str(err) if err else None})

        results = run_pool(pending, worker, concurrency=concurrency,
                           rate_per_min=rate_per_min, on_done=on_done)
        for _item, result, _err in results:
            if result:
                summary.confirmed += 1
            else:
                summary.failed += 1

        manifest.close()
    finally:
        client.close()

    return summary
