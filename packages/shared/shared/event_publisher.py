"""Fire-and-forget HTTP webhook helpers for cross-service status events.

All helpers in this module are safe to call without awaiting a result.
Any network errors are logged and swallowed so that callers are never
interrupted by a transient delivery failure.

The webhook target URL is read from the ``PACS_WEBHOOK_URL`` environment
variable at call time.  If the variable is unset or empty, the call is
a no-op — this lets services run normally when the pacs-simulator is not
active (e.g. in production or non-demo environments).
"""

import json
import logging
import os
import urllib.request
from typing import Optional

logger = logging.getLogger(__name__)


def publish_study_status(
    *,
    study_instance_uid: Optional[str],
    alias_id: Optional[str],
    org_id: str,
    status: str,
    webhook_url: Optional[str] = None,
) -> None:
    """POST a study status change event to the configured PACS_WEBHOOK_URL.

    The call is fire-and-forget: if the POST raises for any reason the
    exception is logged at ERROR level and the function returns normally so
    that the caller's control flow is never interrupted.

    If neither ``webhook_url`` nor ``PACS_WEBHOOK_URL`` env var is set/non-empty
    the function returns immediately without making any network call.

    Args:
        study_instance_uid: DICOM Study Instance UID, or None.
        alias_id: Anonymised alias UUID, or None.
        org_id: Organisation identifier.
        status: Current study status string (e.g. ``"anonymised"``).
        webhook_url: Explicit webhook target URL. If provided, overrides the
            ``PACS_WEBHOOK_URL`` environment variable. Callers that manage their
            own dynamic config (e.g. the gateway) should pass it here.
    """
    url = webhook_url or os.environ.get("PACS_WEBHOOK_URL", "")
    if not url:
        return

    try:
        payload = json.dumps(
            {
                "type": "study_status",
                "study_instance_uid": study_instance_uid,
                "alias_id": alias_id,
                "org_id": org_id,
                "status": status,
            }
        ).encode()
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=3)  # noqa: S310
    except Exception:  # noqa: BLE001
        logger.error(
            "publish_study_status failed for org_id=%s status=%s",
            org_id,
            status,
            exc_info=True,
        )
