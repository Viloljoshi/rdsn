"""Result ingest worker — re-identifies AI result DICOMs and delivers to hospital PACS.

Consumes RESULT_INGEST_JOBS from Valkey via BLMOVE, re-injects PHI into the result
SOP using the existing reidentify_dicom helper, stores re-identified bytes to
processed/ in MinIO, and optionally C-STOREs to the source or override hospital AE.

Job payload (enqueued by gateway or forward_engine on AI result receipt):
    {
        "study_id": <int>,
        "alias_id": <uuid str>,
        "org_id": <str>,
        "sop_uid": <str>,
        "sop_class_uid": <str>,
        "minio_key": <str>,          # key inside minio_bucket_anonymised
        "source_ae_title": <str>,
        "source_host": <str>,
        "source_port": <int>,
        "retry_count": <int>         # optional, defaults to 0
    }
"""

import io
import json
import logging

import pydicom
from pynetdicom import AE

from shared.egress import send_dicomweb

from .reidentify import reidentify_dicom

# Treat malformed private tags (odd byte length) as Unknown VR instead of raising
# BytesLengthException — matches the setting used in anon_engine and reidentify.py.
pydicom.config.convert_wrong_length_to_UN = True

logger = logging.getLogger(__name__)

_MAX_RETRIES = 3
# Network timeout for pynetdicom associations (seconds).
_DICOM_NETWORK_TIMEOUT = 30


# ── C-STORE delivery ──────────────────────────────────────────────────────────


def _cstore_result(sop_bytes: bytes, ae_title: str, host: str, port: int) -> None:
    """Send one result SOP file via DICOM C-STORE to the hospital PACS.

    Raises:
        RuntimeError: If the association cannot be established or C-STORE fails.
    """
    ae = AE()
    ae.network_timeout = _DICOM_NETWORK_TIMEOUT

    # Parse the SOP class from the file so we negotiate the right context.
    try:
        dcm = pydicom.dcmread(io.BytesIO(sop_bytes))
        sop_class = getattr(dcm, "SOPClassUID", None)
    except Exception as exc:
        raise RuntimeError(f"Cannot parse result SOP bytes: {exc}") from exc

    if sop_class:
        ae.add_requested_context(sop_class)
    else:
        # Fallback: request common SR / GSPS / SEG presentation contexts
        for ctx_uid in (
            "1.2.840.10008.5.1.4.1.1.88.33",   # Comprehensive SR
            "1.2.840.10008.5.1.4.1.1.88.67",   # Enhanced SR
            "1.2.840.10008.5.1.4.1.1.88.22",   # Basic Text SR
            "1.2.840.10008.5.1.4.1.1.11.1",    # GSPS
            "1.2.840.10008.5.1.4.1.1.66.4",    # Segmentation
        ):
            ae.add_requested_context(ctx_uid)

    assoc = ae.associate(host, int(port), ae_title=ae_title)
    if not assoc.is_established:
        raise RuntimeError(
            f"C-STORE: could not establish association to {ae_title}@{host}:{port}"
        )

    try:
        status = assoc.send_c_store(dcm)
        status_code = getattr(status, "Status", None) if status is not None else None
        if status is None:
            raise RuntimeError("C-STORE: send_c_store returned None (connection lost)")
        if status_code != 0x0000:
            raise RuntimeError(f"C-STORE: non-success status 0x{status_code:04X}")
        logger.debug("C-STORE success: %s → %s@%s:%s", getattr(dcm, "SOPInstanceUID", "?"), ae_title, host, port)
    finally:
        try:
            assoc.release()
        except Exception:
            logger.exception("C-STORE: error releasing association")


# ── Routing rule helpers ───────────────────────────────────────────────────────


def _get_delivery_target(job: dict, db_factory):
    """Return (enabled, protocol, ae_title, host, port, endpoint_url) for delivery.

    Checks the routing_rules table for result_return_ae_override; falls back
    to the source AE details stored in the job dict.

    The override may select the delivery protocol:
        cstore (default) — uses ae_title / host / port
        dicomweb         — uses endpoint_url (STOW-RS base URL)
    The source-AE fallback is always C-STORE (the study arrived over C-STORE and
    no DICOMweb URL is known for the originating node).

    Returns:
        Tuple of (enabled: bool, protocol: str, ae_title: str|None,
                  host: str|None, port: int|None, endpoint_url: str|None).
    """
    study_id = job["study_id"]
    # Defaults from job payload (source AE — always C-STORE)
    source_ae = job.get("source_ae_title")
    source_host = job.get("source_host")
    source_port = job.get("source_port")

    conn = db_factory()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT rr.result_return_enabled, rr.result_return_ae_override
                    FROM routing_rules rr
                    JOIN studies s ON s.matched_rule_id = rr.id
                    WHERE s.id = %s
                    LIMIT 1
                    """,
                    (study_id,),
                )
                rule_row = cur.fetchone()
    except Exception as exc:
        logger.warning("Could not query routing rule for study_id=%s: %s", study_id, exc)
        rule_row = None
    finally:
        conn.close()

    if rule_row is None:
        # No routing rule found — default to enabled, use source AE (C-STORE).
        return True, "cstore", source_ae, source_host, source_port, None

    result_return_enabled, override = rule_row

    if not result_return_enabled:
        return False, "cstore", None, None, None, None

    if override:
        protocol = override.get("protocol", "cstore")
        if protocol == "dicomweb":
            return True, "dicomweb", None, None, None, override.get("endpoint_url")
        return (
            True,
            "cstore",
            override.get("ae_title"),
            override.get("host"),
            override.get("port"),
            None,
        )

    return True, "cstore", source_ae, source_host, source_port, None


# ── Status helpers ────────────────────────────────────────────────────────────


def _update_status(study_id: int, status: str, db_factory) -> None:
    """Update the studies.status column for the given study_id."""
    conn = db_factory()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE studies SET status = %s, updated_at = now() WHERE id = %s",
                    (status, study_id),
                )
    except Exception as exc:
        logger.error("Failed to update study status to %s for study_id=%s: %s", status, study_id, exc)
    finally:
        conn.close()


def _mark_failed(study_id: int, db_factory, reason: str) -> None:
    """Transition the study to ai_result_failed and log the reason."""
    logger.error("ai_result_failed: study_id=%s reason=%s", study_id, reason)
    _update_status(study_id, "ai_result_failed", db_factory)


# ── Main job processor ────────────────────────────────────────────────────────


def process_result_ingest_job(
    job: dict,
    db_factory,
    minio_client,
    redis_client,
    settings,
    ledger_client,
    audit_client,
) -> None:
    """Process one result ingest job from the RESULT_INGEST_JOBS queue.

    Orchestrates: MinIO load → PHI re-injection → processed/ store →
    routing rule check → optional C-STORE delivery → status update → audit event.

    Args:
        job: Parsed job dict (see module docstring for required keys).
        db_factory: Callable returning a new psycopg2 connection (called per DB op).
        minio_client: Minio client instance.
        redis_client: redis.Redis instance (for retry re-enqueue).
        settings: ResultEngineSettings instance.
        ledger_client: LedgerClient instance for PHI lookup.
        audit_client: AuditClient instance for audit events.
    """
    from shared.queue_names import RESULT_INGEST_JOBS

    alias_id = job["alias_id"]
    org_id = job["org_id"]
    sop_uid = job["sop_uid"]
    minio_key = job["minio_key"]
    study_id = job["study_id"]
    retry_count = int(job.get("retry_count", 0))

    logger.info(
        "Processing result_ingest_job: org=%s alias_id=%s sop_uid=%s retry=%d",
        org_id, alias_id, sop_uid, retry_count,
    )

    # 1. Load result SOP from MinIO (anonymised bucket — AI vendor wrote it there).
    try:
        response = minio_client.get_object(settings.minio_bucket_anonymised, minio_key)
        try:
            sop_bytes = response.read()
        finally:
            response.close()
            response.release_conn()
    except Exception as exc:
        logger.error("Failed to load result SOP from MinIO key=%s: %s", minio_key, exc)
        _mark_failed(study_id, db_factory, f"MinIO load error: {exc}")
        return

    # 2. Re-identify: inject PHI back into DICOM tags (private tags preserved).
    try:
        phi_tags = ledger_client.lookup(org_id=org_id, alias_id=alias_id)
        reid_bytes = reidentify_dicom(sop_bytes, phi_tags)
    except Exception as exc:
        logger.error("Re-identification failed for alias_id=%s: %s", alias_id, exc)
        _mark_failed(study_id, db_factory, f"re-identification error: {exc}")
        return

    # 3. Store re-identified bytes to processed/ bucket.
    processed_key = f"processed/{org_id}/{alias_id}/results/{sop_uid}.dcm"
    try:
        minio_client.put_object(
            settings.minio_bucket_processed,
            processed_key,
            io.BytesIO(reid_bytes),
            length=len(reid_bytes),
            content_type="application/dicom",
        )
        logger.info(
            "Re-identified result stored: alias_id=%s key=%s bytes=%d",
            alias_id, processed_key, len(reid_bytes),
        )
    except Exception as exc:
        logger.error("Failed to store re-identified result to MinIO: %s", exc)
        _mark_failed(study_id, db_factory, f"MinIO put error: {exc}")
        return

    # 4. Check routing rule for delivery configuration.
    result_return_enabled, protocol, ae_title, host, port, endpoint_url = _get_delivery_target(
        job, db_factory
    )

    if not result_return_enabled:
        # result_return_enabled = false: file is available in MinIO; no PACS delivery.
        _update_status(study_id, "ai_result_available", db_factory)
        audit_client.record(
            event_type="study_ai_result_available",
            org_id=org_id,
            alias_id=alias_id,
            actor="result-engine",
            outcome="success",
            metadata={"processed_key": processed_key, "delivery": "disabled"},
        )
        logger.info("ai_result_available (delivery disabled): alias_id=%s", alias_id)
        return

    # 5. Validate delivery target (protocol-specific required fields).
    if protocol == "dicomweb":
        target_ok = bool(endpoint_url)
    else:
        target_ok = bool(ae_title and host and port)
    if not target_ok:
        logger.warning(
            "No %s delivery target resolved for alias_id=%s — marking ai_result_available",
            protocol, alias_id,
        )
        _update_status(study_id, "ai_result_available", db_factory)
        audit_client.record(
            event_type="study_ai_result_available",
            org_id=org_id,
            alias_id=alias_id,
            actor="result-engine",
            outcome="success",
            metadata={"processed_key": processed_key, "delivery": "no_target"},
        )
        return

    # 6. Enforce retry limit before attempting C-STORE.
    if retry_count >= _MAX_RETRIES:
        logger.error(
            "Max retries (%d) exceeded for alias_id=%s — marking ai_result_failed",
            _MAX_RETRIES, alias_id,
        )
        _mark_failed(study_id, db_factory, "max retries exceeded")
        return

    # 7. Deliver result to hospital PACS via the configured protocol.
    try:
        if protocol == "dicomweb":
            send_dicomweb([reid_bytes], endpoint_url, None)
            delivery_meta = {"processed_key": processed_key, "protocol": "dicomweb", "endpoint_url": endpoint_url}
            target_desc = f"STOW-RS {endpoint_url}"
        else:
            _cstore_result(reid_bytes, ae_title, host, int(port))
            delivery_meta = {
                "processed_key": processed_key,
                "protocol": "cstore",
                "ae_title": ae_title,
                "host": host,
                "port": port,
            }
            target_desc = f"{ae_title}@{host}:{port}"
        _update_status(study_id, "ai_result_delivered", db_factory)
        audit_client.record(
            event_type="study_ai_result_delivered",
            org_id=org_id,
            alias_id=alias_id,
            actor="result-engine",
            outcome="success",
            metadata=delivery_meta,
        )
        logger.info(
            "ai_result_delivered: alias_id=%s via %s → %s", alias_id, protocol, target_desc
        )
    except Exception as exc:
        logger.error(
            "PACS delivery failed (attempt %d/%d) for alias_id=%s: %s",
            retry_count + 1, _MAX_RETRIES, alias_id, exc,
        )
        # Re-enqueue with incremented retry count.
        retry_job = {**job, "retry_count": retry_count + 1}
        redis_client.lpush(RESULT_INGEST_JOBS, json.dumps(retry_job))
