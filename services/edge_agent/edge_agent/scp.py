"""Edge inbound DICOM C-STORE SCP — the PACS push-ingest source.

A slim pynetdicom Storage SCP that lets a hospital PACS / modality auto-forward
new studies to the edge. It is additive: received studies converge on the SAME
pipeline as folder ingest via ``Ingestor.ingest_study_bytes``.

Design (see docs/plans/2026-06-10-001):
  * Allowlist enforced IN the C-STORE handler (not require_calling_aet) so
    C-ECHO stays open to any caller for connectivity testing.
  * DURABLE per-study accumulation: each accepted instance is written to the
    incoming dir and a transient tracking row's idle clock is reset, so a study
    split across associations is reassembled correctly (no premature flush) and
    memory stays bounded. A periodic sweep CAS-claims idle studies and hands the
    bytes to the Ingestor, then purges the incoming dir.
  * Resource caps + backpressure (0xA700) and rate-limited, sanitised rejection
    logging guard the open-port surface; the NETWORK ACL is the real boundary.

Security note: the calling AE title is cleartext and spoofable. The allowlist is
fail-closed defense-in-depth, NOT authentication — the trust boundary is the
interface bind + a source-IP firewall ACL to the PACS (mandated in the runbook).
There is NO DICOM-TLS in v1; inbound bytes are unencrypted.
"""

import hashlib
import io
import logging
import os
import re
import shutil
import threading
import uuid
from collections import defaultdict

import pydicom

# Tolerate vendor-malformed private tags (must be set in every dcmread process).
pydicom.config.convert_wrong_length_to_UN = True

from pynetdicom import AE, AllStoragePresentationContexts, build_context, evt  # noqa: E402
from pynetdicom.sop_class import Verification  # noqa: E402

from .ingest import _StudyMeta  # noqa: E402

logger = logging.getLogger(__name__)

# DICOM UID character set (PS3.5 §9.1): digits + dots, 1–64 chars. Parity with
# dicom_scp/handler.py. NOTE: this rejects adversarial junk but still permits
# values like "." / ".." — so the UID is NEVER used directly as a path
# component. We hash it (sha256) for the on-disk dir/file names; the real UID
# lives only in the tracking-row PK. That removes any path-traversal risk.
_DICOM_UID_RE = re.compile(r"^[0-9.]{1,64}$")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")

# C-STORE response status codes.
STATUS_SUCCESS = 0x0000
STATUS_OUT_OF_RESOURCES = 0xA700   # refused: unauthorised AE, backpressure, or oversized
STATUS_CANNOT_UNDERSTAND = 0xC000  # dataset decode / invalid UID

# Full storage presentation contexts incl. compressed transfer syntaxes — mirror
# dicom_scp so the SCP accepts JPEG / JPEG 2000 / JPEG-LS / RLE studies.
_TRANSFER_SYNTAXES = [
    "1.2.840.10008.1.2", "1.2.840.10008.1.2.1",
    "1.2.840.10008.1.2.4.50", "1.2.840.10008.1.2.4.51", "1.2.840.10008.1.2.4.70",
    "1.2.840.10008.1.2.4.80", "1.2.840.10008.1.2.4.81",
    "1.2.840.10008.1.2.4.90", "1.2.840.10008.1.2.4.91", "1.2.840.10008.1.2.5",
]
_ALL_STORAGE_CONTEXTS = [
    build_context(cx.abstract_syntax, _TRANSFER_SYNTAXES)
    for cx in AllStoragePresentationContexts
]


def _safe_name(uid: str) -> str:
    """Path-safe, collision-free dir/file stem for a DICOM UID."""
    return hashlib.sha256(uid.encode("utf-8")).hexdigest()


def _sanitise_ae(ae: str) -> str:
    """Length-bound + strip control chars from an untrusted AE title (log-injection guard)."""
    return _CTRL_RE.sub("?", (ae or ""))[:64]


class EdgeStoreSCP:
    """Inbound C-STORE SCP feeding the edge pipeline."""

    def __init__(self, *, settings, ingestor, state):
        self._settings = settings
        self._ingestor = ingestor
        self._state = state
        self._incoming = settings.scp_incoming_dir
        self._allowed = set(settings.allowed_calling_aes)
        self._server = None
        self._lock = threading.Lock()
        self._rejections: dict[str, int] = defaultdict(int)
        self._late_after_flush = 0
        self._backpressure = 0
        os.makedirs(self._incoming, exist_ok=True)

    # ── Calling-AE extraction (decode/strip parity with dicom_scp handler) ────
    @staticmethod
    def _calling_ae(event) -> str:
        try:
            ae = event.assoc.requestor.ae_title
            if isinstance(ae, bytes):
                return ae.decode("ascii", errors="replace").strip()
            return str(ae).strip() if ae else ""
        except Exception:
            return ""

    @staticmethod
    def _decoded_size_estimate(ds) -> int:
        """Estimate the DECODED pixel size from header tags WITHOUT decompressing.

        Decompression-bomb guard: a small compressed instance can decode to a
        huge raster. We compute rows×cols×samples×(bits/8)×frames from metadata
        (cheap header reads) rather than calling pixel_array (the bomb itself).
        """
        try:
            rows = int(getattr(ds, "Rows", 0) or 0)
            cols = int(getattr(ds, "Columns", 0) or 0)
            spp = int(getattr(ds, "SamplesPerPixel", 1) or 1)
            bits = int(getattr(ds, "BitsAllocated", 8) or 8)
            frames = int(getattr(ds, "NumberOfFrames", 1) or 1)
            return rows * cols * spp * (bits // 8 or 1) * frames
        except Exception:
            return 0

    # ── Handlers ──────────────────────────────────────────────────────────────
    def handle_echo(self, event) -> int:
        # Open to any caller — connectivity test only, carries no PHI.
        return STATUS_SUCCESS

    def handle_store(self, event) -> int:
        s = self._settings

        # 1. Allowlist (fail-closed). Reject + count BEFORE touching the dataset.
        ae = self._calling_ae(event)
        if ae not in self._allowed:
            with self._lock:
                self._rejections[_sanitise_ae(ae)] += 1
            return STATUS_OUT_OF_RESOURCES

        # 2. Backpressure: shed load early if at capacity.
        if (self._state.scp_pending_count() >= s.scp_max_pending_studies
                or self._state.scp_total_staged_bytes() >= s.scp_max_staged_bytes):
            with self._lock:
                self._backpressure += 1
            logger.warning("scp: backpressure — refusing C-STORE (Out of Resources)")
            return STATUS_OUT_OF_RESOURCES

        # 3. Decode the dataset.
        try:
            ds = event.dataset
        except Exception:
            logger.warning("scp: failed to decode dataset — cannot understand")
            return STATUS_CANNOT_UNDERSTAND

        # 4. Decoded-size (decompression-bomb) guard, header-only.
        if self._decoded_size_estimate(ds) > s.scp_max_decoded_file_bytes:
            logger.warning("scp: instance rejected — decoded size exceeds %d", s.scp_max_decoded_file_bytes)
            return STATUS_OUT_OF_RESOURCES

        # 5. Validate StudyInstanceUID.
        try:
            study_uid = str(ds.StudyInstanceUID)
        except AttributeError:
            logger.warning("scp: C-STORE missing StudyInstanceUID — cannot understand")
            return STATUS_CANNOT_UNDERSTAND
        if not _DICOM_UID_RE.match(study_uid):
            logger.warning("scp: invalid StudyInstanceUID %r — rejecting", study_uid[:80])
            return STATUS_CANNOT_UNDERSTAND

        # 6. SOPInstanceUID for the on-disk filename (hashed → path-safe).
        try:
            raw_sop = str(ds.SOPInstanceUID)
            sop_stem = _safe_name(raw_sop) if _DICOM_UID_RE.match(raw_sop) else uuid.uuid4().hex
        except AttributeError:
            sop_stem = uuid.uuid4().hex

        # 7. Reconstruct the FULL DICOM file (preamble + File Meta + dataset) so the
        # Ingestor's dcmread/anonymise works. file_meta carries the transfer syntax;
        # compressed PixelData is preserved as-is (no decompression here).
        try:
            ds.file_meta = event.file_meta
            buf = io.BytesIO()
            ds.save_as(buf, enforce_file_format=True)
            raw = buf.getvalue()
        except Exception:
            logger.warning("scp: failed to serialise received instance — cannot understand")
            return STATUS_CANNOT_UNDERSTAND
        if len(raw) > s.scp_max_file_bytes:
            logger.warning(
                "scp: instance rejected — %d bytes exceeds %d", len(raw), s.scp_max_file_bytes,
            )
            return STATUS_OUT_OF_RESOURCES

        modality = self._tag(ds, "Modality")
        body_part = self._tag(ds, "BodyPartExamined")

        # 8. Record the instance (resets the idle clock); detect late-after-flush.
        outcome = self._state.scp_record_instance(
            study_uid, len(raw), modality=modality, body_part=body_part,
        )
        if outcome == "late_after_flush":
            with self._lock:
                self._late_after_flush += 1
            logger.warning(
                "scp: late_after_flush — instance for an already-flushed study arrived "
                "and was NOT stored (study_uid hash=%s)", _safe_name(study_uid)[:12],
            )
            return STATUS_SUCCESS  # accept (don't make the PACS retry-loop) but drop loudly

        # 9. Durably stage the bytes under the hashed study dir.
        study_dir = os.path.join(self._incoming, _safe_name(study_uid))
        os.makedirs(study_dir, exist_ok=True)
        tmp = os.path.join(study_dir, f".{sop_stem}.part")
        final = os.path.join(study_dir, f"{sop_stem}.dcm")
        try:
            with open(tmp, "wb") as fh:
                fh.write(raw)
            os.replace(tmp, final)  # atomic — a partial write never looks complete
        except Exception:
            logger.exception("scp: failed to stage instance for study hash=%s", _safe_name(study_uid)[:12])
            return STATUS_OUT_OF_RESOURCES
        return STATUS_SUCCESS

    @staticmethod
    def _tag(ds, keyword: str) -> str | None:
        try:
            val = str(getattr(ds, keyword, "") or "").strip()
            return val[:200] if val else None
        except Exception:
            return None

    # ── Quiescence sweep (driven by the daemon timer) ─────────────────────────
    def sweep(self) -> None:
        """Claim + flush studies idle past the threshold (or past max buffer age)."""
        s = self._settings
        claimable = self._state.scp_claimable(
            s.scp_idle_threshold_seconds, s.scp_max_buffer_age_seconds,
        )
        for row in claimable:
            uid = row["study_uid"]
            if not self._state.scp_claim(uid):
                continue  # another sweep won the CAS
            try:
                self._flush(uid, row)
            except Exception:
                # Leave the row 'claimed' + bytes on disk; startup orphan recovery
                # resets it to 'receiving' for a bounded retry (no poison loop).
                logger.exception("scp: flush failed for study hash=%s", _safe_name(uid)[:12])
        self._flush_rejection_log()

    def _flush(self, study_uid: str, row: dict) -> None:
        study_dir = os.path.join(self._incoming, _safe_name(study_uid))
        blobs: list[bytes] = []
        if os.path.isdir(study_dir):
            for fn in sorted(os.listdir(study_dir)):
                if fn.endswith(".dcm"):
                    with open(os.path.join(study_dir, fn), "rb") as fh:
                        blobs.append(fh.read())
        if not blobs:
            logger.warning("scp: claimed study hash=%s had no staged files", _safe_name(study_uid)[:12])
            self._state.scp_delete(study_uid)
            return
        meta = _StudyMeta(modality=row.get("modality"), body_part=row.get("body_part"))
        self._ingestor.ingest_study_bytes(study_uid, blobs, meta)
        # Purge transient PHI-bearing bytes + tracking row only after a clean flush.
        shutil.rmtree(study_dir, ignore_errors=True)
        self._state.scp_delete(study_uid)
        logger.info("scp: flushed study hash=%s (%d instances)", _safe_name(study_uid)[:12], len(blobs))

    def _flush_rejection_log(self) -> None:
        """Emit aggregated, sanitised rejection/late/backpressure counters, then reset."""
        with self._lock:
            rejections = dict(self._rejections)
            late = self._late_after_flush
            backpressure = self._backpressure
            self._rejections.clear()
            self._late_after_flush = 0
            self._backpressure = 0
        if rejections:
            logger.warning("scp: rejected C-STORE from unauthorised AEs (period): %s", rejections)
        if late:
            logger.warning("scp: %d late_after_flush instance(s) dropped (period)", late)
        if backpressure:
            logger.warning("scp: %d C-STORE refused for backpressure (period)", backpressure)

    def stats(self) -> dict:
        with self._lock:
            return {
                "rejections": dict(self._rejections),
                "late_after_flush": self._late_after_flush,
                "backpressure": self._backpressure,
            }

    # ── Lifecycle ───────────────────────────────────────────────────────────────
    def start(self):
        """Bind + start the SCP (non-blocking; thread per association)."""
        s = self._settings
        ae = AE(ae_title=s.scp_ae_title)
        ae.supported_contexts = _ALL_STORAGE_CONTEXTS
        ae.add_supported_context(Verification)
        ae.maximum_associations = s.scp_maximum_associations
        handlers = [
            (evt.EVT_C_STORE, self.handle_store),
            (evt.EVT_C_ECHO, self.handle_echo),
        ]
        self._server = ae.start_server(
            (s.scp_bind_host, s.scp_port), evt_handlers=handlers, block=False,
        )
        logger.warning(
            "scp: listening UNENCRYPTED on %s:%d (AE=%s) — a source-IP firewall ACL to the "
            "PACS is REQUIRED; allowlist=%s", s.scp_bind_host, s.scp_port, s.scp_ae_title,
            sorted(self._allowed),
        )
        return self._server

    def shutdown(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server = None
