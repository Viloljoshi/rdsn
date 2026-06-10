"""Anonymisation Engine entry point.

Standalone blocking worker — NOT a FastAPI/uvicorn app. The main loop calls
BLMOVE in a tight loop, picking one job at a time from the `anon_jobs` queue.

Atomic job pickup:
    BLMOVE("anon_jobs", "anon_jobs_processing", timeout=0, src="LEFT", dest="RIGHT")

The job stays in `anon_jobs_processing` until successful completion. On crash,
the orphan recovery pass on next startup re-queues or discards stale entries.

Usage (Docker CMD):
    python -m anon_engine.main

Usage (local dev):
    uv run python -m anon_engine.main
"""

import contextlib
import hashlib
import io
import json
import logging
import random
import time
import uuid

import httpx
import psycopg2
import pydicom
import redis
from minio import Minio
from prometheus_client import start_http_server
from pydicom.uid import generate_uid

from shared.event_publisher import publish_study_status
from shared.logging import configure_logging
from shared.queue_names import ANON_JOBS, ANON_JOBS_PROCESSING, DELIVER_JOBS, FORWARD_JOBS
from shared.study_status import StudyStatus
from shared.validation import assess_phi_tags

from .anonymise import anonymise
from .audit_client import AuditClient
from .config import AnonEngineSettings
from .ledger_client import LedgerClient
from .profiles import load_profile
from .validation import validate_phi_removed

logger = logging.getLogger(__name__)

# How often (seconds) the periodic orphan scan runs inside the worker loop.
_ORPHAN_SCAN_INTERVAL = 300  # 5 minutes
# How long (minutes) a study must be stuck in 'anonymising' before re-queuing.
_ORPHAN_ANONYMISING_MINUTES = 10


# ── Database helpers ──────────────────────────────────────────────────────────


def _update_status(conn, org_id: str, study_uid: str, new_status: str, from_status: str) -> bool:
    """Conditionally advance the study status.

    Returns True if the row was updated (expected predecessor), False if the
    row was already in a later state (skip or already processed).
    """
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE studies
                SET status = %s, updated_at = now()
                WHERE org_id = %s AND study_instance_uid = %s AND status = %s
                """,
                (new_status, org_id, study_uid, from_status),
            )
            return cur.rowcount == 1


def _update_anonymised(
    conn,
    org_id: str,
    study_uid: str,
    alias_id: str,
    alias_study_uid: str,
    sha256_original: str,
    sha256_anonymised: str,
    matched_rule_id: int | None = None,
    matched_destination_id: int | None = None,
) -> None:
    """Set status=anonymised and record alias_id, alias_study_uid, + SHA-256 checksums.

    Also records matched_rule_id and matched_destination_id when a routing rule matched.

    Raises RuntimeError if the UPDATE matched 0 rows — indicates a concurrent
    state change moved the study out of 'anonymising' unexpectedly. Leaving the
    job in anon_jobs_processing ensures operator visibility rather than a
    silent no-op that loses the alias/checksum data.
    """
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE studies
                SET status = %s,
                    alias_id = %s::uuid,
                    alias_study_uid = %s,
                    sha256_original = %s,
                    sha256_anonymised = %s,
                    matched_rule_id = %s,
                    matched_destination_id = %s,
                    updated_at = now()
                WHERE org_id = %s AND study_instance_uid = %s AND status = %s
                """,
                (
                    StudyStatus.anonymised,
                    alias_id,
                    alias_study_uid,
                    sha256_original,
                    sha256_anonymised,
                    matched_rule_id,
                    matched_destination_id,
                    org_id,
                    study_uid,
                    StudyStatus.anonymising,
                ),
            )
            if cur.rowcount != 1:
                raise RuntimeError(
                    f"_update_anonymised expected 1 updated row for study {study_uid!r} "
                    f"(org={org_id!r}) but got {cur.rowcount} — expected status='anonymising', "
                    "may have been modified concurrently"
                )


def _update_verify_setup(
    conn,
    org_id: str,
    study_uid: str,
    alias_id: str,
    matched_rule_id: int | None,
    matched_destination_id: int | None,
) -> None:
    """Record alias_id and routing metadata for a verify-mode study.

    Status stays at 'anonymising'. The alias_id is needed to reference the
    study in forward_jobs and audit events without performing anonymisation.

    Raises RuntimeError if the UPDATE matched 0 rows — unexpected concurrent
    state change.
    """
    with conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE studies
                SET alias_id = %s::uuid,
                    matched_rule_id = %s,
                    matched_destination_id = %s,
                    updated_at = now()
                WHERE org_id = %s AND study_instance_uid = %s AND status = %s
                """,
                (alias_id, matched_rule_id, matched_destination_id, org_id, study_uid, StudyStatus.anonymising),
            )
            if cur.rowcount != 1:
                raise RuntimeError(
                    f"_update_verify_setup expected 1 updated row for study {study_uid!r} "
                    f"(org={org_id!r}) but got {cur.rowcount}"
                )


# ── Manifest hash helpers ─────────────────────────────────────────────────────


def _compute_manifest_hash(pairs: list[tuple[str, str]]) -> str:
    """Compute a canonical SHA-256 manifest hash over (sop_uid, file_sha256) pairs.

    Pairs are sorted by sop_uid string before hashing to ensure determinism
    regardless of the order files were processed.

    Args:
        pairs: List of (sop_instance_uid, sha256_hex) tuples.

    Returns:
        Hex SHA-256 digest of the canonically serialised manifest.
    """
    sorted_pairs = sorted(pairs, key=lambda p: p[0])
    canonical = json.dumps(sorted_pairs, sort_keys=True).encode()
    return hashlib.sha256(canonical).hexdigest()


# ── Routing constants ─────────────────────────────────────────────────────────

# Modalities that require human review before forwarding (burned-in PHI risk: R23).
_PHI_FLAGGED_MODALITIES: frozenset[str] = frozenset({"US", "SC", "NM"})

# Maps DICOM keyword used in rule conditions to the studies table column.
_CONDITION_TAG_TO_COLUMN: dict[str, str] = {
    "Modality": "modality",
    "BodyPartExamined": "body_part_examined",
    "StudyDescription": "study_description",
    "ReferringPhysicianName": "referring_physician",
    "InstitutionName": "institution_name",
}


# ── Routing helpers ───────────────────────────────────────────────────────────


def _rule_matches(conditions: list, study_tags: dict[str, str | None]) -> bool:
    """Return True if ALL conditions match the study tags (AND logic).

    Empty conditions always match (catch-all rule).
    Unknown tag keywords are silently skipped (condition treated as non-matching
    when the stored value is absent).
    Comparison is case-insensitive.

    When a condition's value is a list (multi-select Modality), OR logic is used:
    the study tag must match any value in the list.
    """
    for condition in conditions:
        tag = condition.get("tag")
        expected = condition.get("value")
        if not tag or expected is None:
            continue  # skip malformed condition objects
        actual = study_tags.get(tag)
        if actual is None:
            return False  # required tag was not stored for this study
        if isinstance(expected, list):
            # OR logic: actual must match any value in the list (case-insensitive).
            # Non-string list elements are skipped; if none remain the condition fails.
            candidates = {str(v).upper() for v in expected if isinstance(v, str)}
            if str(actual).upper() not in candidates:
                return False
        else:
            if str(actual).upper() != str(expected).upper():
                return False
    return True


def _evaluate_routing_rules(
    org_id: str,
    study_uid: str,
    db_factory,
) -> tuple[int | None, int | None, int | None, str | None, bool, str | None]:
    """Evaluate routing rules against stored study metadata.

    Queries routing_rules ordered by priority ASC, applies AND-logic condition
    matching against the study's stored tag columns.

    Returns:
        (matched_rule_id, matched_destination_id, matched_profile_id, modality,
         assurance_enabled, assurance_alert_webhook)
        matched_* are None on no match or error; assurance_enabled is False on no
        match or error.
    """
    try:
        with contextlib.closing(db_factory()) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT modality, body_part_examined, study_description,
                           referring_physician, institution_name
                    FROM studies
                    WHERE org_id = %s AND study_instance_uid = %s
                    """,
                    (org_id, study_uid),
                )
                study_row = cur.fetchone()

        if study_row is None:
            logger.warning(
                "Routing: no studies row for org=%s study=%s", org_id, study_uid
            )
            return None, None, None, None, False, None

        modality, body_part, study_desc, referring_physician, institution = study_row
        study_tags: dict[str, str | None] = {
            "Modality": modality,
            "BodyPartExamined": body_part,
            "StudyDescription": study_desc,
            "ReferringPhysicianName": referring_physician,
            "InstitutionName": institution,
        }

        with contextlib.closing(db_factory()) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, destination_id, profile_id, conditions,
                           assurance_enabled, assurance_alert_webhook
                    FROM routing_rules
                    WHERE org_id = %s AND enabled = TRUE
                    ORDER BY priority ASC
                    """,
                    (org_id,),
                )
                rules = cur.fetchall()

        for rule_id, destination_id, rule_profile_id, conditions, rule_assurance_enabled, rule_alert_webhook in rules:
            if not conditions:
                conditions = []
            if _rule_matches(conditions, study_tags):
                logger.info(
                    "Routing: rule %d matched for org=%s study=%s → destination=%s profile=%s assurance=%s",
                    rule_id, org_id, study_uid, destination_id, rule_profile_id, rule_assurance_enabled,
                )
                return rule_id, destination_id, rule_profile_id, modality, bool(rule_assurance_enabled), rule_alert_webhook

        logger.debug("Routing: no rule matched for org=%s study=%s", org_id, study_uid)
        return None, None, None, modality, False, None

    except Exception:
        logger.exception(
            "Routing: failed to evaluate rules for org=%s study=%s — using Strict fallback",
            org_id, study_uid,
        )
        return None, None, None, None, False, None


def _dispatch_after_anonymised(
    org_id: str,
    study_uid: str,
    alias_id: str,
    matched_rule_id: int | None,
    matched_destination_id: int | None,
    modality: str | None,
    redis_client,
    db_factory,
) -> None:
    """Dispatch the study after anonymization.

    - Rule matched + PHI-flagged modality (US/SC/NM): set status pending_review.
    - Rule matched + non-flagged modality: enqueue forward_jobs, set status forwarding.
    - No rule matched: fall back to auto-send (_maybe_enqueue_deliver).

    All errors are caught and logged — this helper must never crash the caller.
    """
    if matched_rule_id is None or matched_destination_id is None:
        _maybe_enqueue_deliver(org_id, study_uid, alias_id, redis_client, db_factory)
        return

    if modality and modality.upper() in _PHI_FLAGGED_MODALITIES:
        # Hold for human review — do not forward automatically
        try:
            with contextlib.closing(db_factory()) as conn:
                _update_status(
                    conn, org_id, study_uid,
                    StudyStatus.pending_review, StudyStatus.anonymised,
                )
            logger.info(
                "Study %s (org=%s) set to pending_review (modality=%s, rule=%d)",
                study_uid, org_id, modality, matched_rule_id,
            )
        except Exception:
            logger.exception(
                "Failed to set pending_review for org=%s study=%s", org_id, study_uid
            )
    else:
        # Enqueue for AI destination forwarding
        try:
            job_payload = json.dumps({
                "org_id": org_id,
                "alias_id": alias_id,
                "destination_id": matched_destination_id,
            })
            redis_client.rpush(FORWARD_JOBS, job_payload)
            with contextlib.closing(db_factory()) as conn:
                _update_status(
                    conn, org_id, study_uid,
                    StudyStatus.forwarding, StudyStatus.anonymised,
                )
            logger.info(
                "Enqueued forward_job for org=%s alias_id=%s → destination=%d (rule=%d)",
                org_id, alias_id, matched_destination_id, matched_rule_id,
            )
        except Exception:
            logger.exception(
                "Failed to enqueue forward_job for org=%s alias_id=%s", org_id, alias_id
            )


# ── Auto-deliver helper ───────────────────────────────────────────────────────


def _maybe_enqueue_deliver(
    org_id: str,
    study_uid: str,
    alias_id: str,
    redis_client,
    db_factory,
) -> None:
    """Conditionally enqueue a deliver job based on platform auto-send config.

    Reads `auto_send_mode` from `platform_settings`. If it is ``"off"`` or
    absent, returns immediately. For ``"same_pacs"`` or ``"custom_pacs"``
    modes, resolves the destination details and pushes a deliver job payload
    onto the DELIVER_JOBS Redis queue.

    All errors are caught and logged — this helper must never crash the
    caller's anon job processing.
    """
    try:
        with contextlib.closing(db_factory()) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT value FROM platform_settings WHERE key = %s",
                    ("auto_send_mode",),
                )
                row = cur.fetchone()

        mode = row[0] if row else None
        if not mode or mode == "off":
            return

        # Protocol defaults to C-STORE; only custom_pacs may select DICOMweb STOW-RS.
        protocol = "cstore"
        destination_ae = ""
        destination_host = ""
        destination_port = 0
        destination_url = ""

        if mode == "same_pacs":
            # The study arrived over C-STORE; we only know the source AE/host/port.
            # same_pacs is therefore always C-STORE (no DICOMweb URL is known).
            with contextlib.closing(db_factory()) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT source_ae_title, source_host, source_port
                        FROM studies
                        WHERE org_id = %s AND study_instance_uid = %s
                        """,
                        (org_id, study_uid),
                    )
                    study_row = cur.fetchone()

            if study_row is None:
                logger.warning(
                    "auto-send same_pacs: no studies row for org=%s study=%s — skipping",
                    org_id, study_uid,
                )
                return

            destination_ae, destination_host, destination_port = study_row
            if destination_ae is None or destination_host is None or destination_port is None:
                logger.warning(
                    "auto-send same_pacs: NULL source PACS fields for org=%s study=%s "
                    "(ae=%r host=%r port=%r) — skipping",
                    org_id, study_uid, destination_ae, destination_host, destination_port,
                )
                return

            destination_port = int(destination_port)

        elif mode == "custom_pacs":
            keys = (
                "auto_send_protocol",
                "auto_send_ae",
                "auto_send_host",
                "auto_send_port",
                "auto_send_url",
            )
            settings_map: dict[str, str] = {}
            with contextlib.closing(db_factory()) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT key, value FROM platform_settings WHERE key = ANY(%s)",
                        (list(keys),),
                    )
                    for k, v in cur.fetchall():
                        settings_map[k] = v

            protocol = settings_map.get("auto_send_protocol") or "cstore"

            if protocol == "dicomweb":
                destination_url = settings_map.get("auto_send_url") or ""
                if not destination_url:
                    logger.warning(
                        "auto-send custom_pacs: protocol=dicomweb but auto_send_url is "
                        "missing/empty — skipping",
                    )
                    return
            else:
                required = ("auto_send_ae", "auto_send_host", "auto_send_port")
                missing = [k for k in required if not settings_map.get(k)]
                if missing:
                    logger.warning(
                        "auto-send custom_pacs: missing/empty platform_settings keys %s — skipping",
                        missing,
                    )
                    return
                destination_ae = settings_map["auto_send_ae"]
                destination_host = settings_map["auto_send_host"]
                destination_port = int(settings_map["auto_send_port"])

        else:
            logger.warning("auto-send: unknown mode %r — skipping", mode)
            return

        job_payload = json.dumps(
            {
                "org_id": org_id,
                "alias_id": alias_id,
                "study_instance_uid": study_uid,
                "protocol": protocol,
                "destination_ae": destination_ae,
                "destination_host": destination_host,
                "destination_port": destination_port,
                "destination_url": destination_url,
                "actor": "auto-send",
            }
        )
        redis_client.rpush(DELIVER_JOBS, job_payload)
        logger.info(
            "auto-send: enqueued deliver job for org=%s study=%s alias_id=%s mode=%s protocol=%s",
            org_id, study_uid, alias_id, mode, protocol,
        )

    except Exception:
        logger.exception(
            "auto-send: failed to enqueue deliver job for org=%s study=%s — continuing",
            org_id, study_uid,
        )


# ── Verify mode helpers ───────────────────────────────────────────────────────


def _fire_assurance_alert(webhook_url: str, payload: dict) -> None:
    """POST an assurance violation alert to webhook_url. Fire-and-forget; never raises."""
    try:
        with httpx.Client(timeout=3.0) as client:
            client.post(webhook_url, json=payload)
    except Exception:
        logger.warning("Failed to fire assurance alert to %s", webhook_url)


def _run_verify_mode(
    raw_job: bytes,
    org_id: str,
    study_uid: str,
    matched_rule_id: int | None,
    matched_destination_id: int | None,
    assurance_alert_webhook: str | None,
    minio_client,
    redis_client,
    db_factory,
    audit_client: "AuditClient | None",
) -> None:
    """Verify-mode branch: PHI-check originals, forward if clean, block if PHI found.

    This path is taken when the matched routing rule has assurance_enabled=True
    and the job does NOT carry force_anonymise=True (the operator recovery flag).

    No anonymisation is performed. Original files are forwarded as-is if clean.
    """
    # Pre-generate alias_id for audit/forward reference (no alias_study_uid —
    # anonymisation is skipped entirely in verify mode).
    alias_id = str(uuid.uuid4())

    # Record alias_id + routing metadata while status stays at 'anonymising'.
    with contextlib.closing(db_factory()) as conn:
        _update_verify_setup(conn, org_id, study_uid, alias_id, matched_rule_id, matched_destination_id)

    # Enumerate all original files for this study.
    prefix = f"{org_id}/{study_uid}/"
    objects = list(minio_client.list_objects("originals", prefix=prefix, recursive=True))

    if not objects:
        # No files — treat as clean and forward (empty study edge case).
        logger.warning(
            "Verify mode: no objects under originals/%s — forwarding as clean (0 files)",
            prefix,
        )
        _verify_forward(
            raw_job, org_id, study_uid, alias_id, matched_destination_id,
            redis_client, db_factory, audit_client,
        )
        return

    # Run PHI assessment on every file, accumulating violations per SOP UID.
    violations_by_sop: dict[str, list[str]] = {}

    for obj in objects:
        object_name = obj.object_name
        response = minio_client.get_object("originals", object_name)
        try:
            raw_bytes = response.read()
        finally:
            response.close()
            response.release_conn()

        result = assess_phi_tags(raw_bytes, strict=False)
        if result.violations:
            key_stem = object_name.rsplit("/", 1)[-1]
            sop_uid = key_stem[:-4] if key_stem.endswith(".dcm") else key_stem
            violations_by_sop[sop_uid] = result.violations

    if violations_by_sop:
        _verify_block(
            raw_job, org_id, study_uid, alias_id,
            violations_by_sop, assurance_alert_webhook,
            redis_client, db_factory, audit_client,
        )
    else:
        _verify_forward(
            raw_job, org_id, study_uid, alias_id, matched_destination_id,
            redis_client, db_factory, audit_client,
        )


def _verify_forward(
    raw_job: bytes,
    org_id: str,
    study_uid: str,
    alias_id: str,
    matched_destination_id: int | None,
    redis_client,
    db_factory,
    audit_client: "AuditClient | None",
) -> None:
    """Enqueue forward_jobs with verify_mode=True and transition to 'forwarding'."""
    job_payload = json.dumps({
        "org_id": org_id,
        "alias_id": alias_id,
        "destination_id": matched_destination_id,
        "verify_mode": True,
        "study_uid": study_uid,
    })
    redis_client.rpush(FORWARD_JOBS, job_payload)

    with contextlib.closing(db_factory()) as conn:
        _update_status(conn, org_id, study_uid, StudyStatus.forwarding, StudyStatus.anonymising)

    publish_study_status(
        study_instance_uid=study_uid,
        alias_id=alias_id,
        org_id=org_id,
        status=StudyStatus.forwarding,
    )

    if audit_client is not None:
        audit_client.record(
            event_type="assurance_verify_passed",
            org_id=org_id,
            alias_id=alias_id,
            actor="anon-engine",
            outcome="success",
            study_instance_uid=study_uid,
        )

    logger.info(
        "Verify mode: study %s (org=%s) alias_id=%s — PHI check passed, forwarding originals",
        study_uid, org_id, alias_id,
    )

    removed = redis_client.lrem(ANON_JOBS_PROCESSING, 1, raw_job)
    if removed == 0:
        logger.warning("LREM found 0 matches for verify-mode job after forwarding")


def _verify_block(
    raw_job: bytes,
    org_id: str,
    study_uid: str,
    alias_id: str,
    violations_by_sop: dict[str, list[str]],
    assurance_alert_webhook: str | None,
    redis_client,
    db_factory,
    audit_client: "AuditClient | None",
) -> None:
    """Block a study that failed the verify-mode PHI check."""
    with contextlib.closing(db_factory()) as conn:
        _update_status(conn, org_id, study_uid, StudyStatus.blocked, StudyStatus.anonymising)

    publish_study_status(
        study_instance_uid=study_uid,
        alias_id=alias_id,
        org_id=org_id,
        status=StudyStatus.blocked,
    )

    if audit_client is not None:
        audit_client.record(
            event_type="assurance_verify_blocked",
            org_id=org_id,
            alias_id=alias_id,
            actor="anon-engine",
            outcome="failure",
            study_instance_uid=study_uid,
            metadata={
                "violations_by_sop": violations_by_sop,
                "pixel_data_checked": False,
            },
        )

    if assurance_alert_webhook:
        _fire_assurance_alert(assurance_alert_webhook, {
            "alias_id": alias_id,
            "org_id": org_id,
            "violations_by_sop": violations_by_sop,
            "summary": f"Study blocked: PHI found in {len(violations_by_sop)} SOP instance(s)",
        })

    logger.warning(
        "Verify mode: study %s (org=%s) alias_id=%s BLOCKED — PHI found in %d file(s): %s",
        study_uid, org_id, alias_id, len(violations_by_sop),
        list(violations_by_sop.values())[:3],
    )

    removed = redis_client.lrem(ANON_JOBS_PROCESSING, 1, raw_job)
    if removed == 0:
        logger.warning("LREM found 0 matches for verify-mode job after blocking")


# ── Orphan recovery ───────────────────────────────────────────────────────────


def _recover_orphaned_jobs(redis_client, db_factory, org_id: str) -> None:
    """On startup, recover jobs left in anon_jobs_processing from a prior crash.

    For each entry in anon_jobs_processing:
    - If studies.status is 'anonymised' or later: job completed but LREM
      did not fire — remove from processing queue.
    - If studies.status is 'anonymising' or 'received': job was interrupted —
      push back to the head of anon_jobs for reprocessing.
    """
    processing = redis_client.lrange(ANON_JOBS_PROCESSING, 0, -1)
    if not processing:
        return

    logger.info("Orphan recovery: found %d entries in anon_jobs_processing", len(processing))

    for raw_job in processing:
        try:
            job = json.loads(raw_job)
            study_uid = job.get("study_uid", "")

            with contextlib.closing(db_factory()) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT status FROM studies WHERE org_id = %s AND study_instance_uid = %s",
                        (org_id, study_uid),
                    )
                    row = cur.fetchone()

            if row is None:
                # No DB row — cannot determine state; re-queue defensively
                logger.warning("Orphan: no DB row for study %s — re-queuing", study_uid)
                redis_client.lpush(ANON_JOBS, raw_job)
                redis_client.lrem(ANON_JOBS_PROCESSING, 1, raw_job)
            elif row[0] in {
                StudyStatus.anonymised,
                StudyStatus.delivered,
                StudyStatus.restoring,
                StudyStatus.restored,
                # AI routing statuses — treated as "already completed" for orphan recovery
                StudyStatus.pending_review,
                StudyStatus.blocked,
                StudyStatus.forwarding,
                StudyStatus.forwarded,
                StudyStatus.results_received,
                StudyStatus.reidentifying,
                StudyStatus.ai_completed,
                StudyStatus.forwarding_failed,
            }:
                # Already completed — just clean up the processing queue entry
                logger.info("Orphan: study %s already at status=%s — removing from queue", study_uid, row[0])
                redis_client.lrem(ANON_JOBS_PROCESSING, 1, raw_job)
            else:
                # Interrupted mid-process — push back for reprocessing
                logger.info("Orphan: study %s at status=%s — re-queuing", study_uid, row[0])
                redis_client.lpush(ANON_JOBS, raw_job)
                redis_client.lrem(ANON_JOBS_PROCESSING, 1, raw_job)

        except Exception:
            logger.exception("Orphan recovery failed for raw_job=%r — leaving in queue", raw_job)


def _scan_stale_anonymising(redis_client, db_factory, org_id: str) -> None:
    """Periodic scan: re-queue studies stuck in 'anonymising' for >10 minutes.

    This catches the case where the anon engine process died after advancing
    the status to 'anonymising' but before completing and removing the job
    from anon_jobs_processing — and after the startup orphan recovery has
    already run.
    """
    try:
        with contextlib.closing(db_factory()) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT study_instance_uid, org_id
                    FROM studies
                    WHERE status = %s
                      AND updated_at < now() - (%s * INTERVAL '1 minute')
                    """,
                    (StudyStatus.anonymising, _ORPHAN_ANONYMISING_MINUTES),
                )
                rows = cur.fetchall()

        if not rows:
            return

        logger.info("Periodic orphan scan: %d stale 'anonymising' studies found", len(rows))
        for study_uid, row_org_id in rows:
            job_payload = json.dumps({"org_id": row_org_id, "study_uid": study_uid}).encode()
            redis_client.lpush(ANON_JOBS, job_payload)
            logger.info(
                "Re-queued stale anonymising study %s (org=%s)", study_uid, row_org_id
            )

    except Exception:
        logger.exception("Periodic stale-anonymising scan failed")


# ── Job processing ────────────────────────────────────────────────────────────


def _process_job(
    raw_job: bytes,
    settings: AnonEngineSettings,
    minio_client,
    redis_client,
    db_factory,
    ledger_client: LedgerClient,
    audit_client: AuditClient | None = None,
) -> None:
    """Process one anonymisation job end-to-end (study-level).

    Enumerates all files under the study prefix in MinIO, anonymises each one,
    writes per-file output to the 'anonymised' bucket, computes manifest hashes,
    and advances the DB status to 'anonymised' atomically only after all files
    are processed.

    The job stays in anon_jobs_processing for the full duration. On success,
    LREM removes it. On failure, an exception is raised and the job remains in
    the processing queue for operator inspection / orphan recovery on restart.

    The raw_job bytes are used verbatim for LREM — never re-serialise the
    parsed dict, as key ordering changes would cause LREM to find 0 matches.
    """
    job = json.loads(raw_job)
    org_id = job["org_id"]
    study_uid = job["study_uid"]
    # Optional routing fields — present only when a routing rule matched (Unit 3+).
    # profile_id=None falls back to Strict Safe Harbor in load_profile().
    profile_id: int | None = job.get("profile_id")
    # Note: 's3_key' is intentionally not read here — it was dropped from the
    # anon_jobs payload in the study-level processing refactor. The restore_jobs
    # payload is unchanged and still uses 's3_key'.

    logger.info(
        "Processing anon_job: org=%s study=%s profile_id=%s",
        org_id, study_uid, profile_id,
    )

    # ── Mark as anonymising (conditional — only from 'received') ─────────────
    with contextlib.closing(db_factory()) as conn:
        updated = _update_status(conn, org_id, study_uid, StudyStatus.anonymising, StudyStatus.received)

    if not updated:
        # Study is already in a later state — job is a duplicate or stale entry.
        # Remove from processing queue without re-processing.
        logger.info("Study %s already past 'received' — skipping (stale job)", study_uid)
        redis_client.lrem(ANON_JOBS_PROCESSING, 1, raw_job)
        return

    publish_study_status(
        study_instance_uid=study_uid,
        alias_id=None,
        org_id=org_id,
        status=StudyStatus.anonymising,
    )

    # ── Evaluate routing rules ────────────────────────────────────────────────
    # Query DB for enabled routing rules and match against stored study tags.
    # Falls back gracefully (all None/False) on error — Strict profile, no forwarding.
    matched_rule_id, matched_destination_id, matched_profile_id, matched_modality, \
        assurance_enabled, assurance_alert_webhook = \
        _evaluate_routing_rules(org_id, study_uid, db_factory)

    # ── Verify mode branch ───────────────────────────────────────────────────
    # When assurance_enabled=True and the job is not a force-anonymise recovery,
    # skip anonymisation entirely and verify the originals are already clean.
    if assurance_enabled and not job.get("force_anonymise"):
        _run_verify_mode(
            raw_job, org_id, study_uid,
            matched_rule_id, matched_destination_id, assurance_alert_webhook,
            minio_client, redis_client, db_factory, audit_client,
        )
        return

    # ── Load anonymization profile ────────────────────────────────────────────
    # Routing rule's profile takes precedence over job payload profile_id.
    # Falls back to ({}, None) → Strict behaviour when no profile is resolved.
    effective_profile_id = matched_profile_id if matched_profile_id is not None else profile_id
    tag_actions, base_profile = load_profile(db_factory, effective_profile_id)

    # Generate a per-study date offset once, shared across all files.
    # Using ±180 days keeps re-identified dates plausible for clinical review.
    date_offset_days = random.randint(-180, 180)

    # ── Generate study-level aliases (once, shared by all files) ─────────────
    alias_id = str(uuid.uuid4())
    alias_study_uid = generate_uid()

    # ── Enumerate all files under the study prefix ────────────────────────────
    prefix = f"{org_id}/{study_uid}/"
    objects = list(minio_client.list_objects("originals", prefix=prefix, recursive=True))

    if not objects:
        logger.warning(
            "No objects found under originals/%s — advancing to 'anonymised' with 0 files",
            prefix,
        )
        # Compute empty manifest hashes so the columns are consistent
        sha256_original = _compute_manifest_hash([])
        sha256_anonymised = _compute_manifest_hash([])
        with contextlib.closing(db_factory()) as conn:
            _update_anonymised(
                conn, org_id, study_uid, alias_id, alias_study_uid,
                sha256_original, sha256_anonymised,
                matched_rule_id=matched_rule_id,
                matched_destination_id=matched_destination_id,
            )
        publish_study_status(
            study_instance_uid=study_uid,
            alias_id=alias_id,
            org_id=org_id,
            status=StudyStatus.anonymised,
        )
        if audit_client is not None:
            audit_client.record(
                event_type="study.anonymised",
                org_id=org_id,
                alias_id=alias_id,
                actor="anon-engine",
                outcome="success",
                study_instance_uid=study_uid,
            )
        _dispatch_after_anonymised(
            org_id, study_uid, alias_id,
            matched_rule_id, matched_destination_id, matched_modality,
            redis_client, db_factory,
        )
        redis_client.lrem(ANON_JOBS_PROCESSING, 1, raw_job)
        return

    logger.info(
        "Study %s: found %d file(s) under originals/%s",
        study_uid, len(objects), prefix,
    )

    # ── Per-file anonymisation loop ───────────────────────────────────────────
    # Accumulate (sop_uid, sha256) pairs for manifest hash computation.
    original_pairs: list[tuple[str, str]] = []
    anon_pairs: list[tuple[str, str]] = []
    phi_dict: dict = {}
    first_anon_bytes: bytes = b""

    for idx, obj in enumerate(objects):
        object_name = obj.object_name
        logger.debug("Anonymising file %d/%d: %s", idx + 1, len(objects), object_name)

        # Download — may raise; exception propagates, job stays in processing queue
        response = minio_client.get_object("originals", object_name)
        try:
            raw_bytes = response.read()
        finally:
            response.close()
            response.release_conn()

        original_sha256 = hashlib.sha256(raw_bytes).hexdigest()

        # Anonymise — reuses alias_study_uid for all files; new SOPInstanceUID per file.
        # profile_config and date_offset_days are consistent across all files in the study.
        anon_bytes, file_phi_dict = anonymise(
            raw_bytes,
            alias_patient_id=alias_id,
            alias_study_uid=alias_study_uid,
            profile_config=tag_actions,
            base_profile=base_profile,
            date_offset_days=date_offset_days,
        )
        anon_sha256 = hashlib.sha256(anon_bytes).hexdigest()

        # Capture PHI and first-file bytes from idx=0 (all files share the same patient)
        if idx == 0:
            phi_dict = file_phi_dict
            first_anon_bytes = anon_bytes

        # Extract the anonymised SOPInstanceUID (regenerated by anonymise())
        anon_ds = pydicom.dcmread(io.BytesIO(anon_bytes))
        anon_sop_uid = str(anon_ds.SOPInstanceUID)

        # Derive original SOP UID from the object key: prefix/{sop_uid}.dcm
        # Fall back to the object name stem if key format is unexpected.
        key_stem = object_name.rsplit("/", 1)[-1]
        original_sop_uid = key_stem[:-4] if key_stem.endswith(".dcm") else key_stem

        # Accumulate manifest pairs
        original_pairs.append((original_sop_uid, original_sha256))
        anon_pairs.append((anon_sop_uid, anon_sha256))

        # Write anonymised file: anonymised/{org_id}/{alias_id}/{anon_sop_uid}.dcm
        anon_s3_key = f"{org_id}/{alias_id}/{anon_sop_uid}.dcm"
        minio_client.put_object(
            "anonymised",
            anon_s3_key,
            io.BytesIO(anon_bytes),
            length=len(anon_bytes),
            content_type="application/dicom",
        )
        logger.debug("Written anonymised file: anonymised/%s", anon_s3_key)

    logger.info(
        "Study %s: all %d file(s) anonymised → alias_id=%s alias_study_uid=%s",
        study_uid, len(objects), alias_id, alias_study_uid,
    )

    # ── Compute manifest hashes ───────────────────────────────────────────────
    sha256_original = _compute_manifest_hash(original_pairs)
    sha256_anonymised = _compute_manifest_hash(anon_pairs)

    # ── Store encrypted PHI in Secure Ledger ─────────────────────────────────
    # PHI taken from first file. Failure here leaves status as 'anonymising'.
    # Operator must re-run the ledger store manually or via reconciliation.
    ledger_client.store(alias_id=alias_id, org_id=org_id, phi_payload=phi_dict)
    logger.info("Stored PHI in Secure Ledger: alias_id=%s", alias_id)

    # ── Advance status to anonymised ─────────────────────────────────────────
    # Only after ALL MinIO writes AND Ledger write succeed.
    with contextlib.closing(db_factory()) as conn:
        _update_anonymised(
            conn, org_id, study_uid, alias_id, alias_study_uid,
            sha256_original, sha256_anonymised,
            matched_rule_id=matched_rule_id,
            matched_destination_id=matched_destination_id,
        )
    logger.info("Study %s anonymised → alias_id=%s", study_uid, alias_id)
    publish_study_status(
        study_instance_uid=study_uid,
        alias_id=alias_id,
        org_id=org_id,
        status=StudyStatus.anonymised,
    )
    if audit_client is not None:
        audit_client.record(
            event_type="study.anonymised",
            org_id=org_id,
            alias_id=alias_id,
            actor="anon-engine",
            outcome="success",
            study_instance_uid=study_uid,
        )

    # ── PS3.15 post-anonymisation validation ──────────────────────────────────
    # Validate the first file's anonymised bytes against the PS3.15 remove list.
    # If any PHI tags remain (e.g. a custom profile used "keep" for a protected tag),
    # block forwarding and emit a validation_failed audit event.
    if first_anon_bytes:
        try:
            violations = validate_phi_removed(first_anon_bytes)
        except Exception:
            logger.exception(
                "PS3.15 validation raised an unexpected error for alias_id=%s — blocking forwarding",
                alias_id,
            )
            violations = ["<validation-error>"]

        if violations:
            logger.warning(
                "PS3.15 validation FAILED for alias_id=%s (study=%s): remaining PHI tags: %s — "
                "forwarding blocked",
                alias_id, study_uid, violations,
            )
            if audit_client is not None:
                audit_client.record(
                    event_type="validation_failed",
                    org_id=org_id,
                    alias_id=alias_id,
                    actor="anon-engine",
                    outcome="failure",
                    study_instance_uid=study_uid,
                    metadata={"violations": violations},
                )
            # Transition to 'blocked' so the study is visibly stranded in the
            # dashboard rather than silently staying at 'anonymised'.
            with contextlib.closing(db_factory()) as conn:
                _update_status(conn, org_id, study_uid, StudyStatus.blocked, StudyStatus.anonymised)
            removed = redis_client.lrem(ANON_JOBS_PROCESSING, 1, raw_job)
            if removed == 0:
                logger.warning("LREM found 0 matches for job after validation failure")
            return

    _dispatch_after_anonymised(
        org_id, study_uid, alias_id,
        matched_rule_id, matched_destination_id, matched_modality,
        redis_client, db_factory,
    )

    # ── Remove from processing queue ─────────────────────────────────────────
    # Use the original raw_job bytes — never re-serialise (JSON key order may differ).
    removed = redis_client.lrem(ANON_JOBS_PROCESSING, 1, raw_job)
    if removed == 0:
        logger.warning("LREM found 0 matches for job — job may have been double-removed")


# ── Main loop ─────────────────────────────────────────────────────────────────


def run_loop(
    settings: AnonEngineSettings,
    minio_client,
    redis_client,
    db_factory,
    ledger_client: LedgerClient,
    audit_client: AuditClient | None = None,
) -> None:
    """Blocking job loop. Runs until the process receives SIGTERM/SIGINT."""
    _recover_orphaned_jobs(redis_client, db_factory, settings.org_id)

    logger.info("Anon Engine ready — waiting for jobs on anon_jobs")

    last_orphan_scan = time.monotonic()

    while True:
        # BLMOVE: atomic move from anon_jobs (head/LEFT) → anon_jobs_processing (tail/RIGHT).
        # Returns None only on timeout; with timeout=0 it blocks forever.
        raw_job = redis_client.blmove(
            ANON_JOBS,
            ANON_JOBS_PROCESSING,
            timeout=settings.blmove_timeout,
            src="LEFT",
            dest="RIGHT",
        )
        if raw_job is None:
            # Timeout — opportunity to run the periodic stale-anonymising scan
            now = time.monotonic()
            if now - last_orphan_scan >= _ORPHAN_SCAN_INTERVAL:
                _scan_stale_anonymising(redis_client, db_factory, settings.org_id)
                last_orphan_scan = now
            continue

        try:
            _process_job(raw_job, settings, minio_client, redis_client, db_factory, ledger_client, audit_client)
        except Exception:
            logger.exception(
                "Job processing failed — job remains in anon_jobs_processing for operator review. "
                "raw_job=%r",
                raw_job,
            )

        # Run periodic scan after each job as well (but only if interval has elapsed)
        now = time.monotonic()
        if now - last_orphan_scan >= _ORPHAN_SCAN_INTERVAL:
            _scan_stale_anonymising(redis_client, db_factory, settings.org_id)
            last_orphan_scan = now


def main() -> None:
    settings = AnonEngineSettings()
    configure_logging(level=settings.log_level, service_name=settings.service_name)

    # Prometheus metrics HTTP server — runs in a daemon thread so it doesn't
    # block the main loop and exits automatically when the process dies.
    start_http_server(settings.metrics_port)
    logger.info("Prometheus metrics available on port %d", settings.metrics_port)

    minio_client = Minio(
        settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        secure=settings.minio_secure,
    )

    redis_pool = redis.ConnectionPool.from_url(settings.redis_url, decode_responses=False)
    redis_client = redis.Redis(connection_pool=redis_pool)

    def db_factory():
        return psycopg2.connect(settings.database_url)

    ledger_client = LedgerClient(base_url=settings.secure_ledger_url)
    audit_client = AuditClient(base_url=settings.audit_log_url)

    try:
        run_loop(settings, minio_client, redis_client, db_factory, ledger_client, audit_client)
    finally:
        ledger_client.close()
        audit_client.close()


if __name__ == "__main__":
    main()
