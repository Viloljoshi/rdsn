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
from .display import AssociationTracker, StudyStage
from .profiles import load_profiles

logger = logging.getLogger(__name__)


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
        skip_scp_cleanup: bool = False,
    ) -> None:
        # This only ever handles IMAGE studies now — _on_association_released
        # splits results onto the re-identify path before calling us. (anonymise
        # + upload + forward to AI.)
        def _tracker_stage(stage: StudyStage, **kw) -> None:
            if self._tracker and assoc_id is not None and study_uid_short:
                self._tracker.set_study_stage(assoc_id, study_uid_short, stage, **kw)

        def _progress_cb(done: int, total: int) -> None:
            if self._tracker and assoc_id is not None and study_uid_short:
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
            # If anonymise_study succeeded but upload raised, the on-disk
            # anonymised files are orphaned — clean them up. (anonymise_study
            # self-cleans only when IT raises, so result is None then.)
            if result is not None:
                uploader.cleanup_anon_dir(result)
            return
        finally:
            if not skip_scp_cleanup:
                _cleanup_dir(scp_tmp_dir)

        if result is None:
            return

        if not result.clean:
            self.stats["blocked"] += 1
            _tracker_stage(StudyStage.BLOCKED, alias_id=result.alias_id)
            logger.warning("BLOCKED study from %s — residual PHI: %s",
                           source_ae or "?", ", ".join(result.phi_violations))
            uploader.cleanup_anon_dir(result)
            return

        self.stats["anonymised"] += 1

        # Forward the anonymised study to the AI vendor (Phase 2), unless held.
        # anon_dir is cleaned up AFTER forwarding so the forwarder can still read
        # result.files (the on-disk anonymised DCMs) during the C-STORE push.
        report = lambda status: self._report_status(  # noqa: E731
            alias_id=result.alias_id, alias_study_uid=result.alias_study_uid,
            status=status, files=result.file_count, modality=result.modality,
        )
        try:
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
        finally:
            uploader.cleanup_anon_dir(result)

    # ── result return (AI → re-identify locally → hospital PACS) ──────────────
    def _process_result(self, raw_paths: list[Path], source_ae: str | None) -> None:
        raw: list[bytes] = []
        for path in raw_paths:
            try:
                raw.append(path.read_bytes())
            except Exception as exc:  # noqa: BLE001
                logger.warning("Could not read AI result instance %s: %s", path.name, exc)
        logger.info("◂ AI result received from %s", source_ae or "?")

        # Surface the inbound AI-result stages on the dashboard. Keyed per study by
        # alias_id (resolved from the result's anonymised StudyInstanceUID).
        aliases = self._result_aliases(raw_paths)
        from .display import PipeStep, StepState

        def _step_all(step, state) -> None:
            """Advance a return-half stepper node for every matched study."""
            if self._tracker is None:
                return
            for alias_id in aliases.values():
                self._tracker.mark_result_step(alias_id, step, state)

        def _step_one(alias_id, step, state) -> None:
            if self._tracker is not None:
                self._tracker.mark_result_step(alias_id, step, state)

        for study_uid, alias_id in aliases.items():
            self._report_status(alias_id=alias_id, alias_study_uid=study_uid, status="results_received")

        # AI Results node done; Re-identify node active (for all studies).
        _step_all(PipeStep.AI_RESULT, StepState.DONE)
        _step_all(PipeStep.REIDENT, StepState.ACTIVE)
        for study_uid, alias_id in aliases.items():
            self._report_status(alias_id=alias_id, alias_study_uid=study_uid, status="reidentifying")

        # Collect PER-STUDY delivery outcomes so a partially-failed batch marks
        # each study's stepper correctly (not all-fail / all-pass from an aggregate).
        per_study: dict[str, bool] = {}
        delivered, failed = returner.reidentify_and_return(
            self.cfg, self._ledger, raw, per_study=per_study,
        )
        self.stats["relayed_out"] += delivered
        self.stats["relayed_out_failed"] += failed

        # Advance each study's stepper by its own outcome. Fall back to the
        # aggregate verdict for any study the returner didn't report on.
        for study_uid, alias_id in aliases.items():
            ok = per_study.get(study_uid, failed == 0)
            if ok:
                _step_one(alias_id, PipeStep.REIDENT, StepState.DONE)
                _step_one(alias_id, PipeStep.RETURNED, StepState.DONE)
            else:
                _step_one(alias_id, PipeStep.REIDENT, StepState.FAILED)
                _step_one(alias_id, PipeStep.RETURNED, StepState.FAILED)
            self._report_status(
                alias_id=alias_id, alias_study_uid=study_uid,
                status="ai_completed" if ok else "ai_result_failed",
            )

        marker = "✓" if failed == 0 else "!"
        logger.info("%s re-identified → returned to PACS  ·  %d delivered, %d failed",
                    marker, delivered, failed)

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
                # Spill STOW parts to a temp dir, then run the SAME association
                # handler as the C-STORE path so result/image routing, batching,
                # and the live display all behave identically.
                stow_tmp = Path(tempfile.mkdtemp(prefix="rs_stow_"))
                raw_paths: list[Path] = []
                for i, part_bytes in enumerate(parts):
                    dest = stow_tmp / f"{i:06d}.dcm"
                    dest.write_bytes(part_bytes)
                    raw_paths.append(dest)
                agent._on_association_released(raw_paths, stow_tmp, "STOW-RS")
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

        AI results coming back (SR/SEG/GSPS) are NOT image studies — they take
        the re-identify-and-return path and are never registered as a "Batch"
        panel (which would sit at "Waiting" forever since results don't anonymise).
        """
        # Group files by StudyInstanceUID (header-only read — fast).
        study_files: dict[str, list[Path]] = {}   # uid → [paths]
        study_mods: dict[str, str | None] = {}    # uid → modality (first seen)
        study_sop_results: dict[str, int] = {}    # uid → count of result-SOP instances

        for path in raw_paths:
            try:
                ds = pydicom.dcmread(str(path), stop_before_pixels=True)
                uid = str(getattr(ds, "StudyInstanceUID", "") or "") or f"file:{path.name}"
                mod = str(getattr(ds, "Modality", "") or "") or None
                result_flag = self._is_result(ds)
            except Exception:  # noqa: BLE001
                uid = f"file:{path.name}"
                mod = None
                result_flag = False
            if uid not in study_files:
                study_files[uid] = []
                study_mods[uid] = mod
                study_sop_results[uid] = 0
            study_files[uid].append(path)
            if result_flag:
                study_sop_results[uid] += 1

        total_files = len(raw_paths)
        src = source_ae or "?"

        # Decide per study group: is this an AI RESULT coming back (re-identify +
        # return to PACS), or an IMAGE study from the hospital PACS (anonymise)?
        #
        # The decisive signal is the LEDGER: an AI result carries the anonymised
        # `alias_study_uid` we assigned at anonymisation time, so it resolves in
        # the local ledger. An inbound PACS image study carries its ORIGINAL
        # StudyInstanceUID, which is NOT in the ledger. SOP class alone is wrong —
        # a normal CT/MR study often bundles a dose-report SR or screenshot SC,
        # and that must not flip the whole study onto the re-identify path.
        def _is_result_study(uid: str) -> bool:
            paths = study_files[uid]
            # An all-results group with no ledger entry can't be re-identified
            # anyway — but check the ledger first (authoritative).
            if self._ledger is not None and not uid.startswith("file:"):
                try:
                    self._ledger.alias_id_by_study_uid(self.cfg.org_id, uid)
                    return True  # we anonymised this UID → it's a returning result
                except ledger_mod.LedgerNotFound:
                    pass
            # Fallback (e.g. ledger unavailable): treat as a result only if EVERY
            # instance is a result SOP class — a pure SR/SEG/GSPS association.
            return study_sop_results[uid] == len(paths) and study_sop_results[uid] > 0

        image_uids = [u for u in study_files if not _is_result_study(u)]
        result_uids = [u for u in study_files if _is_result_study(u)]

        # ── AI result return path — no batch panel, just log + re-identify ──
        if result_uids:
            result_paths = [p for u in result_uids for p in study_files[u]]
            try:
                self._process_result(result_paths, source_ae)
            finally:
                # If there are NO image studies, clean up now; otherwise the
                # image path below owns scp_tmp_dir cleanup.
                if not image_uids:
                    _cleanup_dir(scp_tmp_dir)
            if not image_uids:
                return

        # ── image study path — register a batch panel and anonymise ──
        # Register with tracker before any processing starts so all studies
        # appear in the display immediately (not one-by-one as they complete).
        image_file_count = sum(len(study_files[u]) for u in image_uids)
        assoc_id: int | None = None
        if self._tracker:
            assoc_id = self._tracker.begin_association(src, image_file_count)
            for uid in image_uids:
                self._tracker.add_study(assoc_id, uid, study_mods.get(uid), len(study_files[uid]))
        else:
            logger.info("received %d file(s) from %s", total_files, src)

        # If the redaction models are still loading, the per-study anonymise call
        # will block until they're ready. Tell the operator their push landed and
        # is queued — not lost — so the wait reads as expected.
        if not self._pixel_models_ready():
            logger.info("received %d file(s) from %s — queued, waiting for "
                        "redaction models to finish loading…", image_file_count, src)

        # Process each image study. Raw files all live in scp_tmp_dir — we pass it
        # to every _process_study call but suppress cleanup until the end so
        # we don't delete files that subsequent studies still need.
        try:
            for uid in image_uids:
                paths = study_files[uid]
                uid_short = uid[-12:] if len(uid) > 12 else uid
                self._process_study(
                    paths,
                    scp_tmp_dir,
                    source_ae,
                    assoc_id=assoc_id,
                    study_uid_short=uid_short,
                    skip_scp_cleanup=True,  # we clean up below after all studies
                )
        finally:
            _cleanup_dir(scp_tmp_dir)
            if self._tracker and assoc_id:
                self._tracker.end_association(assoc_id)

    @staticmethod
    def _pixel_models_ready() -> bool:
        """True if the pixel stack is absent (nothing to wait on) or already warm.

        False only while the models are still loading — used to tell the operator
        a freshly-received study is queued behind the one-time warmup."""
        try:
            from radiantshield_anonymiser import (
                pixel_redaction_installed, pixel_redaction_is_warm,
            )
        except Exception:  # noqa: BLE001
            return True
        # Cheap presence check (find_spec) — never triggers the heavy native import.
        if not pixel_redaction_installed():
            return True
        return pixel_redaction_is_warm()

    def _warmup_pixel_models(self) -> None:
        """Blocking pre-load of the OCR + PII models (best-effort, never raises).

        Sets ``tracker.warming`` around the load so the live header shows a
        "starting up" banner. The _get_ocr/_get_analyzer singletons make the
        first study a no-op once this completes. Shared by the background (live)
        and blocking (verbose) entry points below.
        """
        tracker = self._tracker
        try:
            from radiantshield_anonymiser import (
                pixel_redaction_available, pixel_redaction_warmup,
            )
        except Exception:  # noqa: BLE001 — slim build without the pixel stack
            return
        if not pixel_redaction_available():
            return
        if tracker is not None:
            tracker.set_warming(True)
        logger.info("Warming up burnt-in redaction models (OCR + PII)…")
        try:
            ok = pixel_redaction_warmup()
        finally:
            if tracker is not None:
                tracker.set_warming(False)
        if ok:
            logger.info("✓ Burnt-in redaction models ready")

    def start_pixel_warmup_background(self) -> None:
        """Run the model warmup in a daemon thread (after PIN, inside live display).

        Off the main thread so the live display appears immediately; the load is
        GIL-heavy so the refresh may briefly stutter, with the ``warming`` banner
        (+ elapsed timer) explaining the pause. Started AFTER the PIN prompt — see
        the ordering note in __main__._run_agent for why pre-PIN warmup is unsafe
        (it would block the PIN prompt from rendering).
        """
        threading.Thread(target=self._warmup_pixel_models, daemon=True,
                         name="rs-pixel-warmup").start()

    def warmup_pixel_models_blocking(self) -> None:
        """Run the model warmup inline and return when ready (verbose mode).

        The caller wraps this in a spinner so the ~1-min one-time load is clearly
        communicated and the first study isn't a silent cold-load.
        """
        self._warmup_pixel_models()

    # ── lifecycle ─────────────────────────────────────────────────────────────
    def start(self) -> None:
        # SECURITY/ORDERING INVARIANT: open the ledger FIRST. open_ledger() prompts
        # for (and validates) the operator PIN; if it's wrong or missing it raises
        # PassphraseError and we return before binding any listener — so the edge
        # CANNOT receive a single DICOM file until the PIN is entered. Pixel-model
        # warmup may run in parallel with the PIN prompt (it touches no PHI and
        # opens no port), but the SCP bind below is the gate that goes live, and it
        # only runs after the ledger unlocks.
        self._ledger = ledger_mod.open_ledger(self.cfg)
        self._profile = load_profiles(self.cfg.profiles_path).default()
        self._client = GatewayClient(self.cfg)

        # Only NOW — ledger unlocked — do we open the C-STORE listener. Nothing
        # above this line accepts inbound files; nothing must be reordered before
        # the open_ledger() PIN gate.
        self._scp = StoreSCP(
            port=self.listen_port, ae_title=self.edge_ae,
            on_release=self._on_association_released,
        )
        self._scp.start()

        # NOTE: pixel-model warmup is kicked off by the CLI AFTER this method
        # returns (PIN entered, listener bound), inside the live-display context.
        # It is intentionally NOT started here and NOT before the PIN prompt: the
        # model import is native and GIL-bound, so a pre-PIN warmup would block the
        # PIN prompt from even rendering (~40s blank screen). Post-PIN warmup keeps
        # the prompt instant and surfaces the load via the "starting up" banner.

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
