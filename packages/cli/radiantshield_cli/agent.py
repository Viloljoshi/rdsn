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
from .dicom_recv import StoreSCP
from .profiles import load_profiles

logger = logging.getLogger(__name__)


class _MarkupAdapter(logging.LoggerAdapter):
    """Flags each record so RichHandler renders its Rich colour markup.

    Only the agent's own (controlled, bracket-safe) event lines use this — so the
    coloured ✓/→/✗ markers render without risking markup errors on third-party logs.
    """

    def process(self, msg, kwargs):
        kwargs.setdefault("extra", {}).setdefault("markup", True)
        return msg, kwargs


log = _MarkupAdapter(logger, {})


def _ds_to_bytes(ds: pydicom.Dataset) -> bytes:
    """Serialise a received dataset back to Part-10 bytes for anonymisation."""
    buf = io.BytesIO()
    ds.save_as(buf, enforce_file_format=True)
    return buf.getvalue()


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

    def _result_aliases(self, datasets: list[pydicom.Dataset]) -> dict[str, str]:
        """Map each result study's anonymised UID → public alias_id (deduped).

        Results carry ``alias_study_uid`` as their StudyInstanceUID; the dashboard
        keys studies by ``alias_id``, so we resolve it via the local ledger. Studies
        with no ledger entry are skipped (they can't be re-identified anyway)."""
        out: dict[str, str] = {}
        if self._ledger is None:
            return out
        for ds in datasets:
            study_uid = str(getattr(ds, "StudyInstanceUID", "") or "")
            if not study_uid or study_uid in out:
                continue
            try:
                out[study_uid] = self._ledger.alias_id_by_study_uid(self.cfg.org_id, study_uid)
            except ledger_mod.LedgerNotFound:
                continue
        return out

    def _process_study(self, datasets: list[pydicom.Dataset], source_ae: str | None) -> None:
        # Route: an AI result (SR/SEG/GSPS) → re-identify + return; otherwise an
        # image study from the PACS → anonymise + upload + forward to AI.
        if datasets and self._is_result(datasets[0]):
            self._process_result(datasets, source_ae)
            return

        raw_files: list[bytes] = []
        for ds in datasets:
            try:
                raw_files.append(_ds_to_bytes(ds))
            except Exception as exc:  # noqa: BLE001
                logger.warning("Could not serialise received instance: %s", exc)
        if not raw_files:
            return
        log.info("[cyan]▸[/] received [bold]%d[/] file(s) from [magenta]%s[/]",
                 len(raw_files), source_ae or "?")
        try:
            result = pipeline.anonymise_study(
                raw_files, profile=self._profile, ledger=self._ledger,
                org_id=self.cfg.org_id, source_ae=source_ae,
            )
            uploader.upload_study(self._client, result)
        except Exception:  # noqa: BLE001
            self.stats["failed"] += 1
            log.exception("[red]✗[/] anonymise/upload failed for study from [magenta]%s[/]",
                          source_ae or "?")
            return

        if not result.clean:
            self.stats["blocked"] += 1
            log.warning("[red]✗ BLOCKED[/] study from [magenta]%s[/] — residual PHI %s [dim](not uploaded)[/]",
                        source_ae or "?", ", ".join(result.phi_violations))
            return

        self.stats["anonymised"] += 1
        log.info("[green]✓[/] anonymised [bold]%d[/] file(s) [green]→ uploaded[/] [dim]PHI-free[/]"
                 "  ·  alias [yellow]%s[/]", result.file_count, result.alias_id[:8])

        # Forward the anonymised study to the AI vendor (Phase 2), unless held.
        report = lambda status: self._report_status(  # noqa: E731 — local status shim
            alias_id=result.alias_id, alias_study_uid=result.alias_study_uid,
            status=status, files=result.file_count, modality=result.modality,
        )
        if self.cfg.review_required:
            report("pending_review")
            log.info("[yellow]⏸[/] [yellow]%s[/] held for review [dim]— not forwarded to AI[/]",
                     result.alias_id[:8])
        elif self.cfg.ai_transport != "none":
            report("forwarding")
            if forwarder.forward_to_ai(self.cfg, result.files):
                report("forwarded")
                log.info("[green]✓[/] forwarded [yellow]%s[/] [green]→ AI[/] [dim](%s)[/]",
                         result.alias_id[:8], self.cfg.ai_transport)
            else:
                report("forwarding_failed")
                log.error("[red]✗[/] forward to AI failed for [yellow]%s[/]", result.alias_id[:8])

    # ── result return (AI → re-identify locally → hospital PACS) ──────────────
    def _process_result(self, datasets: list[pydicom.Dataset], source_ae: str | None) -> None:
        raw = []
        for ds in datasets:
            try:
                raw.append(_ds_to_bytes(ds))
            except Exception as exc:  # noqa: BLE001
                logger.warning("Could not serialise AI result instance: %s", exc)
        log.info("[cyan]◂[/] AI result received from [magenta]%s[/]", source_ae or "?")

        # Surface the inbound AI-result stages on the dashboard. Keyed per study by
        # alias_id (resolved from the result's anonymised StudyInstanceUID).
        aliases = self._result_aliases(datasets)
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
                    datasets = [pydicom.dcmread(io.BytesIO(p)) for p in parts]
                except Exception as exc:  # noqa: BLE001
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(f"STOW parse error: {exc}".encode())
                    return
                agent._process_study(datasets, source_ae="STOW-RS")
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

    # ── lifecycle ─────────────────────────────────────────────────────────────
    def start(self) -> None:
        # Open edge resources: local PHI ledger, configured profile, gateway client.
        self._ledger = ledger_mod.open_ledger(self.cfg)
        self._profile = load_profiles(self.cfg.profiles_path).default()
        self._client = GatewayClient(self.cfg)

        self._scp = StoreSCP(
            port=self.listen_port, ae_title=self.edge_ae, on_release=self._process_study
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
