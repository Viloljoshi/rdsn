"""Resident edge agent — the edge proxy's always-on face.

Runs continuously at the hospital edge:

* **Inbound anonymisation** — a C-STORE SCP (and optional STOW-RS endpoint)
  catches live pushes from the hospital PACS; each study is **anonymised
  locally**, its PHI stored in the **local encrypted ledger**, and only the
  anonymised (PHI-free) study + a status event are uploaded to the platform.
  Raw PHI never leaves the box.
* **Result relay** (``--relay-results``, Phase 2) — polls the gateway for
  completed studies and C-STOREs the re-identified output back to the PACS.

The agent owns long-lived threads and blocks until interrupted.
"""

from __future__ import annotations

import io
import logging
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pydicom

from . import dicom_send, exporter, forwarder, pipeline, returner, stow, uploader
from . import ledger as ledger_mod
from .api import GatewayClient
from .config import Config
from .constants import RESULT_SOP_CLASSES
from .dicom_recv import StoreSCP, _cleanup_dir
from .display import AgentDisplay, AssociationTracker, StudyStage
from .profiles import load_profiles

logger = logging.getLogger(__name__)
log = logger  # plain logger — display handles formatting now


class Agent:
    def __init__(
        self,
        cfg: Config,
        *,
        listen_port: int,
        edge_ae: str,
        stow_port: int | None = None,
        relay_results: bool = False,
        poll_interval: float = 15.0,
        tracker: AssociationTracker | None = None,
    ) -> None:
        self.cfg = cfg
        self.listen_port = listen_port
        self.edge_ae = edge_ae
        self.stow_port = stow_port
        self.relay_results = relay_results
        self.poll_interval = poll_interval

        self._scp: StoreSCP | None = None
        self._stow_server: ThreadingHTTPServer | None = None
        self._stop = threading.Event()
        self._stopped = False  # guards stop() against re-entry / double Ctrl-C
        self._delivered: set[str] = set()
        # Edge resources (opened in start()).
        self._ledger = None
        self._profile = None
        self._client: GatewayClient | None = None
        self.stats = {"anonymised": 0, "blocked": 0, "failed": 0,
                      "relayed_out": 0, "relayed_out_failed": 0}
        # Live display tracker — None means plain logging mode (--verbose or no tty)
        self._tracker: AssociationTracker | None = tracker

    @staticmethod
    def _is_result(ds: pydicom.Dataset) -> bool:
        return str(getattr(ds, "SOPClassUID", "")) in RESULT_SOP_CLASSES

    def _report_status(
        self, *, alias_id: str, alias_study_uid: str, status: str,
        files: int = 0, modality: str | None = None,
    ) -> None:
        """Best-effort study-status push so the dashboard pipeline tracks each AI
        stage. Failures here must never break anonymise/forward/return — the study
        has already been handled; only the dashboard's progress bar would lag."""
        if self._client is None:
            return
        try:
            self._client.report_status({
                "alias_id": alias_id,
                "alias_study_uid": alias_study_uid,
                "status": status,
                "files_received": files,
                "modality": modality,
            })
        except Exception:  # noqa: BLE001
            logger.debug("status report %r failed for %s", status, alias_id[:8], exc_info=True)

    def _result_aliases(self, raw_paths: list[Path]) -> dict[str, str]:
        """Map each result study's anonymised UID → public alias_id (deduped).

        Results carry ``alias_study_uid`` as their StudyInstanceUID; the dashboard
        keys studies by ``alias_id``, so we resolve it via the local ledger. Studies
        with no ledger entry are skipped (they can't be re-identified anyway)."""
        out: dict[str, str] = {}
        if self._ledger is None:
            return out
        for path in raw_paths:
            try:
                ds = pydicom.dcmread(str(path), stop_before_pixels=True)
            except Exception:  # noqa: BLE001
                continue
            study_uid = str(getattr(ds, "StudyInstanceUID", "") or "")
            if not study_uid or study_uid in out:
                continue
            try:
                out[study_uid] = self._ledger.alias_id_by_study_uid(self.cfg.org_id, study_uid)
            except ledger_mod.LedgerNotFound:
                continue
        return out

    def _process_study(
        self,
        raw_paths: list[Path],
        scp_tmp_dir: Path,
        source_ae: str | None,
        *,
        assoc_id: int | None = None,
        study_uid_short: str | None = None,
    ) -> None:
        # Route: an AI result (SR/SEG/GSPS) → re-identify + return; otherwise an
        # image study from the PACS → anonymise + upload + forward to AI.
        first_ds = None
        if raw_paths:
            try:
                first_ds = pydicom.dcmread(str(raw_paths[0]), stop_before_pixels=True)
            except Exception:  # noqa: BLE001
                pass

        if first_ds is not None and self._is_result(first_ds):
            try:
                self._process_result(raw_paths, source_ae)
            finally:
                _cleanup_dir(scp_tmp_dir)
            return

        def _tracker_stage(stage: StudyStage, **kw) -> None:
            if self._tracker and assoc_id and study_uid_short:
                self._tracker.set_study_stage(assoc_id, study_uid_short, stage, **kw)

        def _progress_cb(done: int, total: int) -> None:
            if self._tracker and assoc_id and study_uid_short:
                self._tracker.update_anon_progress(assoc_id, study_uid_short, done)

        _tracker_stage(StudyStage.ANONYMISING)
        result = None
        try:
            result = pipeline.anonymise_study(
                raw_paths, profile=self._profile, ledger=self._ledger,
                org_id=self.cfg.org_id, source_ae=source_ae,
                progress_callback=_progress_cb,
            )
            _tracker_stage(StudyStage.UPLOADING)
            uploader.upload_study(self._client, result)
        except Exception:  # noqa: BLE001
            self.stats["failed"] += 1
            _tracker_stage(StudyStage.FAILED)
            logger.error("anonymise/upload failed for study from %s", source_ae or "?",
                         exc_info=True)
            return
        finally:
            _cleanup_dir(scp_tmp_dir)

        if result is None:
            return

        if not result.clean:
            self.stats["blocked"] += 1
            _tracker_stage(StudyStage.BLOCKED, alias_id=result.alias_id)
            logger.warning("BLOCKED study from %s — residual PHI: %s",
                           source_ae or "?", ", ".join(result.phi_violations))
            return

        self.stats["anonymised"] += 1

        # Forward the anonymised study to the AI vendor (Phase 2), unless held.
        report = lambda status: self._report_status(  # noqa: E731
            alias_id=result.alias_id, alias_study_uid=result.alias_study_uid,
            status=status, files=result.file_count, modality=result.modality,
        )
        if self.cfg.review_required:
            report("pending_review")
            _tracker_stage(StudyStage.DONE, alias_id=result.alias_id, pending_review=True)
        elif self.cfg.ai_transport != "none":
            _tracker_stage(StudyStage.FORWARDING, alias_id=result.alias_id)
            report("forwarding")
            if forwarder.forward_to_ai(self.cfg, result.files):
                report("forwarded")
                _tracker_stage(StudyStage.DONE, alias_id=result.alias_id, forwarded=True)
            else:
                report("forwarding_failed")
                _tracker_stage(StudyStage.DONE, alias_id=result.alias_id)
                logger.error("forward to AI failed for %s", result.alias_id[:8])
        else:
            _tracker_stage(StudyStage.DONE, alias_id=result.alias_id)

    # ── result return (AI → re-identify locally → hospital PACS) ──────────────
    def _process_result(self, raw_paths: list[Path], source_ae: str | None) -> None:
        raw: list[bytes] = []
        for path in raw_paths:
            try:
                raw.append(path.read_bytes())
            except Exception as exc:  # noqa: BLE001
                logger.warning("Could not read AI result instance %s: %s", path.name, exc)
        log.info("[cyan]◂[/] AI result received from [magenta]%s[/]", source_ae or "?")

        # Surface the inbound AI-result stages on the dashboard. Keyed per study by
        # alias_id (resolved from the result's anonymised StudyInstanceUID).
        aliases = self._result_aliases(raw_paths)
        for study_uid, alias_id in aliases.items():
            self._report_status(alias_id=alias_id, alias_study_uid=study_uid, status="results_received")
        for study_uid, alias_id in aliases.items():
            self._report_status(alias_id=alias_id, alias_study_uid=study_uid, status="reidentifying")

        delivered, failed = returner.reidentify_and_return(self.cfg, self._ledger, raw)
        self.stats["relayed_out"] += delivered
        self.stats["relayed_out_failed"] += failed

        final = "ai_completed" if failed == 0 else "ai_result_failed"
        for study_uid, alias_id in aliases.items():
            self._report_status(alias_id=alias_id, alias_study_uid=study_uid, status=final)
        marker = "[green]✓[/]" if failed == 0 else "[yellow]![/]"
        log.info("%s re-identified [green]→ returned to PACS[/]  ·  "
                 "[bold]%d[/] delivered, %d failed", marker, delivered, failed)

    # ── STOW-RS endpoint (DICOMweb push terminates at the edge) ───────────────
    def _make_stow_handler(self):
        agent = self

        class StowHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # silence default stderr logging
                return

            def do_POST(self):  # noqa: N802 (http.server API)
                length = int(self.headers.get("Content-Length", "0") or "0")
                body = self.rfile.read(length) if length else b""
                ctype = self.headers.get("Content-Type", "")
                try:
                    parts = stow.parse_multipart_related(body, ctype)
                except Exception as exc:  # noqa: BLE001
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(f"STOW parse error: {exc}".encode())
                    return
                # Spill STOW parts to a temp dir so _process_study receives
                # paths — same interface as the C-STORE path.
                stow_tmp = Path(tempfile.mkdtemp(prefix="rs_stow_"))
                raw_paths: list[Path] = []
                for i, part_bytes in enumerate(parts):
                    dest = stow_tmp / f"{i:06d}.dcm"
                    dest.write_bytes(part_bytes)
                    raw_paths.append(dest)
                agent._process_study(raw_paths, stow_tmp, "STOW-RS")
                self.send_response(200)
                self.send_header("Content-Type", "application/dicom+json")
                self.end_headers()
                self.wfile.write(b"{}")

        return StowHandler

    # ── result relay (platform → PACS) ────────────────────────────────────────
    def _result_relay_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._relay_results_once()
            except Exception:  # noqa: BLE001
                logger.exception("Result-relay poll failed — will retry")
            self._stop.wait(self.poll_interval)

    def _relay_results_once(self) -> None:
        with GatewayClient(self.cfg) as client:
            studies = exporter._select_studies(client, status=None, since=None)
            for s in studies:
                alias = s["alias_id"]
                if alias in self._delivered:
                    continue
                with tempfile.NamedTemporaryFile(suffix=".zip") as tmp:
                    try:
                        exporter._download_zip(client, alias, s["status"], Path(tmp.name))
                        datasets = exporter._unzip_dicom(Path(tmp.name))
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("Result relay: download failed for %s: %s", alias, exc)
                        continue
                if not datasets:
                    continue
                res = dicom_send.send_datasets(
                    datasets,
                    host=self.cfg.pacs_host,    # type: ignore[arg-type]
                    port=self.cfg.pacs_port,    # type: ignore[arg-type]
                    called_ae=self.cfg.pacs_ae,  # type: ignore[arg-type]
                    calling_ae=self.edge_ae,
                )
                if res.ok:
                    self._delivered.add(alias)
                    self.stats["relayed_out"] += 1
                    logger.info("Relayed result for %s → hospital PACS (%d files)", alias, res.files_sent)
                else:
                    self.stats["relayed_out_failed"] += 1
                    logger.error("Result relay to PACS failed for %s: %s", alias, res.error)

    # ── association handler (groups paths by study, wires tracker) ───────────
    def _on_association_released(
        self, raw_paths: list[Path], scp_tmp_dir: Path, source_ae: str | None
    ) -> None:
        """Called once per DICOM association when EVT_RELEASED fires.

        Groups the spilled files by StudyInstanceUID, registers all studies
        with the tracker (so the display shows them from the start), then
        processes each study in order.
        """
        # Group files by StudyInstanceUID (header-only read — fast).
        study_groups: dict[str, list[Path]] = {}
        for path in raw_paths:
            try:
                ds = pydicom.dcmread(str(path), stop_before_pixels=True)
                uid = str(getattr(ds, "StudyInstanceUID", "") or "") or f"file:{path.name}"
                mod = str(getattr(ds, "Modality", "") or "") or None
            except Exception:  # noqa: BLE001
                uid = f"file:{path.name}"
                mod = None
            if uid not in study_groups:
                study_groups[uid] = []
                study_groups.setdefault(f"_mod_{uid}", [mod])  # store modality
            study_groups[uid].append(path)

        total_files = len(raw_paths)
        src = source_ae or "?"

        # Register with tracker before any processing starts.
        assoc_id: int | None = None
        if self._tracker:
            assoc_id = self._tracker.begin_association(src, total_files)
            for uid, paths in study_groups.items():
                if uid.startswith("_mod_"):
                    continue
                mod = (study_groups.get(f"_mod_{uid}") or [None])[0]
                uid_short = uid[-12:] if len(uid) > 12 else uid
                self._tracker.add_study(assoc_id, uid, mod, len(paths))
        else:
            logger.info("received %d file(s) from %s", total_files, src)

        # Process each study — tmp_dir cleanup happens inside _process_study
        # for the last study; for multi-study associations we pass a no-op dir
        # and clean up once at the end.
        study_items = [(uid, paths) for uid, paths in study_groups.items()
                       if not uid.startswith("_mod_")]
        n = len(study_items)
        for i, (uid, paths) in enumerate(study_items):
            uid_short = uid[-12:] if len(uid) > 12 else uid
            last = i == n - 1
            self._process_study(
                paths,
                scp_tmp_dir if last else Path(tempfile.mkdtemp(prefix="rs_noop_")),
                source_ae,
                assoc_id=assoc_id,
                study_uid_short=uid_short,
            )

        if self._tracker and assoc_id:
            self._tracker.end_association(assoc_id)

    # ── lifecycle ─────────────────────────────────────────────────────────────
    def start(self) -> None:
        # Open edge resources: local PHI ledger, configured profile, gateway client.
        self._ledger = ledger_mod.open_ledger(self.cfg)
        self._profile = load_profiles(self.cfg.profiles_path).default()
        self._client = GatewayClient(self.cfg)

        self._scp = StoreSCP(
            port=self.listen_port, ae_title=self.edge_ae,
            on_release=self._on_association_released,
        )
        self._scp.start()

        if self.stow_port:
            handler = self._make_stow_handler()
            self._stow_server = ThreadingHTTPServer(("0.0.0.0", self.stow_port), handler)
            threading.Thread(target=self._stow_server.serve_forever, daemon=True,
                             name="rs-stow").start()
            logger.info("STOW-RS endpoint listening on 0.0.0.0:%d", self.stow_port)

        if self.relay_results:
            if not (self.cfg.pacs_host and self.cfg.pacs_port and self.cfg.pacs_ae):
                raise ValueError("--relay-results needs a configured hospital PACS (run `rs init`)")
            threading.Thread(target=self._result_relay_loop, daemon=True,
                             name="rs-result-relay").start()
            logger.info("Result relay enabled (poll every %.0fs)", self.poll_interval)

    def run_forever(self) -> None:
        self.start()
        try:
            while not self._stop.is_set():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()

    def stop(self) -> None:
        """Tear the agent down. Idempotent and interrupt-safe: a second Ctrl-C
        arriving mid-shutdown must not crash with a traceback. Each step is
        guarded so one failing teardown doesn't skip the rest, and a stray
        KeyboardInterrupt during a blocking wait is swallowed."""
        if self._stopped:
            return
        self._stopped = True
        self._stop.set()
        for closer in (
            lambda: self._scp.stop() if self._scp is not None else None,
            lambda: self._stow_server.shutdown() if self._stow_server is not None else None,
            lambda: self._client.close() if self._client is not None else None,
        ):
            try:
                closer()
            except KeyboardInterrupt:
                # A second Ctrl-C landed inside a blocking shutdown/wait — ignore
                # it; we're already tearing down.
                pass
            except Exception:  # noqa: BLE001 — best-effort teardown
                logger.debug("error during agent shutdown step", exc_info=True)
