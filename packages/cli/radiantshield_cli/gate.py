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

# DICOM C-STORE status codes. pynetdicom expects the handler to return a plain
# int — there is no `Status` enum in pynetdicom.sop_class. Mirrors the platform
# SCP convention in services/dicom_scp/dicom_scp/handler.py.
STATUS_SUCCESS = 0x0000
STATUS_OUT_OF_RESOURCES = 0xA700

# Visual separator between per-study verdicts in the gate log, so consecutive
# studies are easy to tell apart at a glance.
_LOG_SEP = "─" * 56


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


# One-time guard so the gate's first study announces the OCR model cold-start
# rather than appearing to hang.
_PIXEL_LOAD_NOTED = False


def _verify_dataset(ds) -> VerificationResult:
    """Classify one dataset on BOTH axes — tag-level PHI (shared detector) and
    burnt-in PIXEL PHI (OCR) — and return the worse of the two.

    Falls back to a PS3.15-flag-only check if the anonymiser package is somehow
    unavailable (keeps the gate functional, just shallower).
    """
    try:
        from radiantshield_anonymiser import classify_dataset
    except Exception:
        tag_result = _fallback_verify(ds)
    else:
        v = classify_dataset(ds)
        tag_result = VerificationResult(
            state=v.state,
            indicators=list(v.phi_indicators) + list(v.suspicious_indicators),
            confidence=v.confidence,
        )

    # Tag detection is blind to PHI burned into the image PIXELS (ultrasound
    # banners, scanned forms). Check those too — the gate has no ledger for
    # studies from other anonymisers, so this is Presidio PII detection
    # (names/dates/IDs) on the rendered pixels.
    pixel_result = _check_pixels(ds)
    if pixel_result is None:
        return tag_result
    return _worst_result([tag_result, pixel_result])


def _check_pixels(ds) -> "VerificationResult | None":
    """Detect burnt-in pixel PHI in one dataset. Returns a VerificationResult to
    fold into the tag verdict, or None when there's nothing to add (non-image, or
    pixels verified clean). Never raises — a pixel hiccup must not crash the gate.
    """
    global _PIXEL_LOAD_NOTED
    try:
        import io

        from radiantshield_anonymiser import assess_pixel_phi
    except Exception:
        return None

    if not _PIXEL_LOAD_NOTED:
        _PIXEL_LOAD_NOTED = True
        log.info("First study: loading burnt-in PHI detection models (OCR + PII) — "
                 "one-time, this can take ~1-2 min...")

    try:
        buf = io.BytesIO()
        ds.save_as(buf, enforce_file_format=True)
        pa = assess_pixel_phi(buf.getvalue())  # no ledger → Presidio PII only
    except Exception as exc:  # noqa: BLE001 — never crash the gate over a pixel hiccup
        log.debug("gate pixel check error: %s", exc, exc_info=True)
        return VerificationResult(state="suspicious", confidence=0.6,
                                  indicators=["burnt-in pixel scan failed — could not verify pixels"])

    if pa.phi_regions > 0:
        return VerificationResult(state="phi_present", confidence=0.95,
                                  indicators=[f"burnt-in pixel PHI: {pa.phi_regions} region(s)"])
    if pa.skipped_reason:
        # No pixels at all (e.g. an SR) → nothing to check; don't downgrade.
        if "no pixeldata" in pa.skipped_reason.lower():
            return None
        # Couldn't decode / OCR unavailable on an image → can't assure pixels.
        return VerificationResult(state="suspicious", confidence=0.6,
                                  indicators=[f"burnt-in pixel scan incomplete: {pa.skipped_reason}"])
    return None  # checked, 0 regions → pixels verified clean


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
        try:
            ds = event.dataset
            ds.file_meta = event.file_meta
            study_uid = str(getattr(ds, "StudyInstanceUID", "unknown"))
            with self._lock:
                self._buffers[study_uid].append(ds)
            return STATUS_SUCCESS
        except Exception as exc:
            log.warning("gate store error: %s", exc)
            return STATUS_OUT_OF_RESOURCES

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
                "\n[dim]%s[/]\n[green]●[/] [bold green]GATE PASS[/]   study …%s"
                "\n      confidence [bold]%.0f%%[/]   ·   %d instance(s)\n",
                _LOG_SEP, short_uid, result.confidence * 100, len(datasets),
                extra={"markup": True},
            )
            self.stats["pass"] += 1
        else:
            # Escape any stray '[' so rich markup doesn't swallow indicator text.
            safe = [i.replace("[", "\\[") for i in result.indicators[:5]]
            detail = "".join(f"\n      • {s}" for s in safe) or "\n      • (no details)"
            log.warning(
                "\n[dim]%s[/]\n[bold red]●[/] [bold red]GATE FAIL[/]   study …%s   [red]state=%s[/]"
                "\n   findings:%s\n",
                _LOG_SEP, short_uid, result.state, detail,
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
            "cli_name": getattr(cfg, "cli_name", None),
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
