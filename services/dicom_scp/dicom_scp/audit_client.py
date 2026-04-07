"""HTTP client for the Audit Log internal API."""

import logging

import httpx

logger = logging.getLogger(__name__)


class AuditClient:
    def __init__(self, base_url: str, timeout: float = 10.0) -> None:
        self._client = httpx.Client(base_url=base_url, timeout=timeout)

    def record(
        self,
        event_type: str,
        org_id: str,
        alias_id: str | None,
        actor: str | None,
        outcome: str,
        metadata: dict | None = None,
        study_instance_uid: str | None = None,
    ) -> None:
        payload: dict = {
            "event_type": event_type,
            "org_id": org_id,
            "alias_id": str(alias_id) if alias_id else None,
            "actor": actor,
            "outcome": outcome,
            "metadata": metadata or {},
        }
        if study_instance_uid:
            payload["study_instance_uid"] = study_instance_uid
        try:
            response = self._client.post("/internal/events", json=payload)
            response.raise_for_status()
            logger.debug(
                "Audit event recorded: type=%s org=%s alias_id=%s",
                event_type, org_id, alias_id,
            )
        except httpx.HTTPError as exc:
            # Audit log failure must not block the primary operation — log and continue.
            logger.warning("Failed to record audit event: %s", exc)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "AuditClient":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()
