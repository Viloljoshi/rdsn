"""Vendored constants — kept here so the CLI carries no dependency on the
platform's `shared` package (trust-boundary decision, see the plan §3).

If the platform's `shared.study_status` set changes, mirror it here. These
values are stable wire strings, not behaviour, so the duplication is low-risk.
"""

from __future__ import annotations

# ── DICOM transfer syntaxes offered to remote SCPs ──────────────────────────
# Mirrors services/dicom_scp/deliver.py and pacs_simulator/queue.py so that
# compressed studies (JPEG / JPEG 2000 / JPEG-LS / RLE) pass through untouched.
TRANSFER_SYNTAXES: tuple[str, ...] = (
    "1.2.840.10008.1.2",        # Implicit VR Little Endian
    "1.2.840.10008.1.2.1",      # Explicit VR Little Endian
    "1.2.840.10008.1.2.2",      # Explicit VR Big Endian (retired but still seen)
    "1.2.840.10008.1.2.4.50",   # JPEG Baseline (Process 1)
    "1.2.840.10008.1.2.4.51",   # JPEG Extended (Process 2 & 4)
    "1.2.840.10008.1.2.4.70",   # JPEG Lossless (Process 14)
    "1.2.840.10008.1.2.4.80",   # JPEG-LS Lossless
    "1.2.840.10008.1.2.4.81",   # JPEG-LS Near-Lossless
    "1.2.840.10008.1.2.4.90",   # JPEG 2000 Lossless Only
    "1.2.840.10008.1.2.4.91",   # JPEG 2000
    "1.2.840.10008.1.2.5",      # RLE Lossless
)

# ── Study status sets (vendored from shared.study_status) ───────────────────
# Statuses whose anonymised/restored output is safe to export out of the
# platform. `delivered`/`anonymised` expose the anonymised ZIP; the AI/restore
# states expose re-identified output.
EXPORTABLE_STATUSES: frozenset[str] = frozenset(
    {
        "anonymised",
        "delivered",
        "restored",
        "ai_completed",
        "ai_result_available",
        "ai_result_delivered",
    }
)

# Statuses that mean the pipeline has reached a final state (success or failure).
TERMINAL_STATUSES: frozenset[str] = frozenset(
    {
        "restored",
        "ai_completed",
        "blocked",
        "forwarding_failed",
        "ai_result_delivered",
        "ai_result_failed",
    }
)

# Statuses indicating an unrecoverable failure.
FAILURE_STATUSES: frozenset[str] = frozenset(
    {"blocked", "forwarding_failed", "ai_result_failed"}
)

# ── Defaults ────────────────────────────────────────────────────────────────
DEFAULT_GATEWAY_URL = "http://localhost:8000"
DEFAULT_SCP_HOST = "localhost"          # platform DICOM SCP (ingestion)
DEFAULT_SCP_PORT = 11112
DEFAULT_SCP_AE = "DICOM_SCP"
DEFAULT_EDGE_AE = "RS_EDGE"  # this CLI's calling/listening AE (DICOM AE titles ≤ 16 chars)
DEFAULT_EDGE_LISTEN_PORT = 11119
DEFAULT_STOW_PORT = 8089

DEFAULT_CONCURRENCY = 4
DEFAULT_RETRY_MAX = 3
DEFAULT_RETRY_BACKOFF_SECONDS = 5

# SOP classes an AI vendor returns (vs image studies the PACS pushes). Used by
# the agent to route a received object: result → re-identify + return to PACS;
# image → anonymise + forward. Mirrors the platform dicom_scp result detection.
RESULT_SOP_CLASSES: frozenset[str] = frozenset(
    {
        "1.2.840.10008.5.1.4.1.1.88.11",   # Basic Text SR
        "1.2.840.10008.5.1.4.1.1.88.22",   # Enhanced SR
        "1.2.840.10008.5.1.4.1.1.88.33",   # Comprehensive SR
        "1.2.840.10008.5.1.4.1.1.88.34",   # Comprehensive 3D SR
        "1.2.840.10008.5.1.4.1.1.11.1",    # Grayscale Softcopy Presentation State
        "1.2.840.10008.5.1.4.1.1.66.4",    # Segmentation
    }
)
