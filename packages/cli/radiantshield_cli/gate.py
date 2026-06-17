"""Assurance Gate — C-STORE SCP that verifies already-anonymised DICOM studies.

After someone else's anonymiser sends DICOM to RS_GATE, this module:
  1. Receives each C-STORE association, buffers the DICOM instances per study.
  2. On association release, runs the verification pipeline on the buffered set.
  3. Posts a pass/fail verdict to the gateway (POST /cli/gate/result).
  4. Logs the verdict locally; dashboard surfaces alerts on fail.

Detection logic (cheapest checks first):
  a. PS3.15 compliance flag — (0012,0062) PatientIdentityRemoved == YES
     + DeidentificationMethodCodeSequence present.  Only this constitutes a
     definitive "confirmed_clean".
  b. Per-field scored heuristics — each tag is evaluated independently using
     field-aware signals (value format, token structure, known dummy patterns,
     plausibility for the VR/field type).  A score ≥ threshold → suspicious;
     a score below threshold with real-looking structure → phi_present.
  c. Deep scan via radiantshield_anonymiser.validation (optional, covers all
     ~617 PS3.15 tags including nested sequences when the package is available).

Result states:
  confirmed_clean  → PS3.15 flag set AND no real/dummy PHI found → POST status=pass
  suspicious       → dummy-pattern values detected (unverified anonymisation)  → fail
  phi_present      → real-looking PHI values scored above threshold             → fail

Key design principle: a dummy-looking value is NEVER treated as evidence of
clean anonymisation — it is always at least suspicious.  Only the PS3.15
compliance flag (PatientIdentityRemoved=YES + DeidentificationMethodCodeSequence)
can produce a confirmed_clean verdict.
"""

from __future__ import annotations

import logging
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from .config import Config

log = logging.getLogger(__name__)


# ── Detection (delegates to the shared, audited anonymiser package) ───────────
#
# All scoring/dummy heuristics live in radiantshield_anonymiser.detect so the
# edge gate and the platform anon-engine share one audited copy with no drift.
# The gate is a thin transport layer: receive → classify → report.


@dataclass
class VerificationResult:
    state: str  # confirmed_clean | suspicious | phi_present
    indicators: list[str] = field(default_factory=list)
    confidence: float = 1.0


def _verify_dataset(ds) -> VerificationResult:
    """Classify one dataset using the shared detector.

    Falls back to a PS3.15-flag-only check if the anonymiser package is somehow
    unavailable (keeps the gate functional, just shallower).
    """
    try:
        from radiantshield_anonymiser import classify_dataset
    except Exception:
        return _fallback_verify(ds)

    v = classify_dataset(ds)
    indicators = list(v.phi_indicators) + list(v.suspicious_indicators)
    return VerificationResult(state=v.state, indicators=indicators, confidence=v.confidence)


def _fallback_verify(ds) -> VerificationResult:
    """Minimal verdict when the shared detector can't be imported: trust only the
    PS3.15 compliance flag, otherwise mark suspicious (fail-safe)."""
    try:
        removed = str(getattr(ds, "PatientIdentityRemoved", "")).strip().upper()
        compliant = removed == "YES" and hasattr(ds, "DeidentificationMethodCodeSequence")
    except Exception:
        compliant = False
    if compliant:
        return VerificationResult(state="confirmed_clean", confidence=0.70,
                                  indicators=["detector unavailable — trusting PS3.15 flag only"])
    return VerificationResult(state="suspicious", confidence=0.50,
                              indicators=["detector unavailable and no PS3.15 flag — cannot verify"])


def _worst_result(results: list[VerificationResult]) -> VerificationResult:
    """Return the worst result across all instances of a study (worst wins)."""
    priority = {"phi_present": 0, "suspicious": 1, "confirmed_clean": 2}
    results.sort(key=lambda r: priority.get(r.state, 99))
    worst = results[0]
    all_indicators: list[str] = []
    for r in results:
        all_indicators.extend(r.indicators)
    worst.indicators = list(dict.fromkeys(all_indicators))  # dedupe, preserve order
    return worst


class AssuranceGate:
    """C-STORE SCP that receives DICOM and verifies it contains no PHI."""

    def __init__(self, cfg: "Config", *, gate_ae: str, gate_port: int) -> None:
        self._cfg = cfg
        self._ae_title = gate_ae
        self._port = gate_port
        self._ae = None
        # Per-study buffers: study_uid → list of Dataset
        self._buffers: dict[str, list] = defaultdict(list)
        self._lock = threading.Lock()
        self.stats = {"pass": 0, "fail": 0, "errors": 0}

    # ── SCP event handlers ────────────────────────────────────────────────────

    def _handle_store(self, event) -> int:
        """EVT_C_STORE — buffer the incoming dataset."""
        from pynetdicom.sop_class import Status
        try:
            ds = event.dataset
            ds.file_meta = event.file_meta
            study_uid = str(getattr(ds, "StudyInstanceUID", "unknown"))
            with self._lock:
                self._buffers[study_uid].append(ds)
            return Status.SUCCESS
        except Exception as exc:
            log.warning("gate store error: %s", exc)
            return 0xA700  # Out of Resources

    def _handle_release(self, event) -> None:
        """EVT_RELEASED — association closed: verify buffered datasets."""
        # Snapshot and clear the buffer atomically.
        with self._lock:
            snapshot = dict(self._buffers)
            self._buffers.clear()

        for study_uid, datasets in snapshot.items():
            try:
                self._verify_and_report(study_uid, datasets)
            except Exception as exc:
                log.error("gate verify error study=%s: %s", study_uid[:8], exc)
                self.stats["errors"] += 1

    # ── Verification + reporting ──────────────────────────────────────────────

    def _verify_and_report(self, study_uid: str, datasets: list) -> None:
        if not datasets:
            return

        per_instance = [_verify_dataset(ds) for ds in datasets]
        result = _worst_result(per_instance)

        passed = result.state == "confirmed_clean"
        short_uid = study_uid[-8:] if len(study_uid) > 8 else study_uid

        if passed:
            log.info(
                "[green]● GATE PASS[/] study=…%s  confidence=%.0f%%  instances=%d",
                short_uid, result.confidence * 100, len(datasets),
                extra={"markup": True},
            )
            self.stats["pass"] += 1
        else:
            log.warning(
                "[bold red]● GATE FAIL[/] study=…%s  state=%s  indicators=%s",
                short_uid, result.state, result.indicators[:3],
                extra={"markup": True},
            )
            self.stats["fail"] += 1

        self._post_result(study_uid, result, len(datasets))

    def _post_result(self, study_uid: str, result: VerificationResult, instance_count: int) -> None:
        """POST pass/fail verdict to the gateway dashboard."""
        cfg = self._cfg
        body = {
            "study_uid_alias": study_uid[-16:],  # never send full UID (may contain site info)
            "status": "pass" if result.state == "confirmed_clean" else "fail",
            "state": result.state,
            "indicators": result.indicators[:10],  # cap to avoid huge payloads
            "confidence": result.confidence,
            "instance_count": instance_count,
            "site": getattr(cfg, "org_id", "unknown"),
        }
        try:
            token_path = cfg.token_path
            token = token_path.read_text().strip() if token_path.exists() else ""
            url = cfg.gateway_url.rstrip("/") + "/cli/gate/result"
            with httpx.Client(timeout=10) as client:
                resp = client.post(url, json=body, headers={"Authorization": f"Bearer {token}"})
                resp.raise_for_status()
        except Exception as exc:
            log.warning("gate: could not post result to gateway: %s", exc)

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def start(self) -> None:
        from pynetdicom import AE, evt
        from pynetdicom.sop_class import Verification
        # Accept all storage SOP classes so we don't reject unknown modalities.
        from pynetdicom.sop_class import _STORAGE_CLASSES

        self._ae = AE(ae_title=self._ae_title)
        self._ae.add_supported_context(Verification)
        for uid in _STORAGE_CLASSES.values():
            self._ae.add_supported_context(uid)

        handlers = [
            (evt.EVT_C_STORE,  self._handle_store),
            (evt.EVT_RELEASED, self._handle_release),
        ]
        log.info("Assurance Gate listening on 0.0.0.0:%d  AE=%s", self._port, self._ae_title)
        # start_server is blocking; run it in a thread if the caller wants async.
        self._server = self._ae.start_server(
            ("0.0.0.0", self._port),
            block=False,
            evt_handlers=handlers,
        )

    def run_forever(self) -> None:
        """Block until interrupted (Ctrl-C)."""
        self.start()
        try:
            threading.Event().wait()  # block indefinitely
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()

    def stop(self) -> None:
        if self._server is not None:
            try:
                self._server.shutdown()
            except Exception:
                pass
        self._server = None
