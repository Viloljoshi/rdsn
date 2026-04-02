"""Fire-and-forget Pub/Sub helpers for cross-service status events.

All helpers in this module are safe to call without awaiting a result.
Any Redis/Valkey errors are logged and swallowed so that callers are never
interrupted by a transient messaging failure.
"""

import json
import logging
from typing import Optional

from shared.queue_names import STUDY_STATUS_CHANGED

logger = logging.getLogger(__name__)


def publish_study_status(
    redis_client,
    *,
    study_instance_uid: Optional[str],
    alias_id: Optional[str],
    org_id: str,
    status: str,
) -> None:
    """Publish a STUDY_STATUS_CHANGED event to the Redis/Valkey pub/sub channel.

    The call is fire-and-forget: if the publish raises for any reason the
    exception is logged at ERROR level and the function returns normally so
    that the caller's control flow is never interrupted.

    Args:
        redis_client: A connected redis.Redis (or compatible) client instance.
        study_instance_uid: DICOM Study Instance UID, or None.
        alias_id: Anonymised alias UUID, or None.
        org_id: Organisation identifier.
        status: Current study status string (e.g. ``"anonymised"``).
    """
    try:
        payload = json.dumps(
            {
                "study_instance_uid": study_instance_uid,
                "alias_id": alias_id,
                "org_id": org_id,
                "status": status,
            }
        )
        redis_client.publish(STUDY_STATUS_CHANGED, payload)
    except Exception:  # noqa: BLE001
        logger.error(
            "publish_study_status failed for org_id=%s status=%s",
            org_id,
            status,
            exc_info=True,
        )
