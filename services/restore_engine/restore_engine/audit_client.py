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
        alias_id: str,
        actor: str,
        outcome: str,
        metadata: dict | None = None,
    ) -> None:
        payload = {
            "event_type": event_type,
            "org_id": org_id,
            "alias_id": alias_id,
            "actor": actor,
            "outcome": outcome,
            "metadata": metadata or {},
        }
        try:
            response = self._client.post("/internal/events", json=payload)
            response.raise_for_status()
            logger.debug("Audit event recorded: type=%s org=%s alias_id=%s", event_type, org_id, alias_id)
        except httpx.HTTPError as exc:
            # Audit log failure must not block restore completion — log and continue.
            logger.warning("Failed to record audit event: %s", exc)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "AuditClient":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()
