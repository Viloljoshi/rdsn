"""HTTP client for the Secure Ledger internal API.

Wraps the two internal endpoints:
    POST /internal/ledger/store   — encrypt and store a PHI↔alias_id mapping
    GET  /internal/ledger/{org_id}/{alias_id} — decrypt and return the PHI payload

Used by both the Anonymisation Engine (store) and Restore Engine (lookup).
"""

import logging

import httpx

logger = logging.getLogger(__name__)


class LedgerClient:
    """Synchronous HTTP client for the Secure Ledger service.

    Uses a persistent httpx.Client for connection reuse. Call .close() when
    the process is shutting down to release the underlying connection pool.
    """

    def __init__(self, base_url: str, timeout: float = 10.0) -> None:
        self._client = httpx.Client(base_url=base_url, timeout=timeout)

    def store(self, alias_id: str, org_id: str, phi_payload: dict) -> None:
        """Store an encrypted PHI mapping.

        Args:
            alias_id: UUID string identifying this study alias.
            org_id: Organisation identifier (must match a configured ledger key).
            phi_payload: Dict of extracted PHI tag values.

        Raises:
            httpx.HTTPStatusError: On 4xx/5xx responses from the Ledger.
            httpx.TransportError: On network-level failures.
        """
        response = self._client.post(
            "/internal/ledger/store",
            json={"alias_id": alias_id, "org_id": org_id, "phi_payload": phi_payload},
        )
        response.raise_for_status()
        logger.debug("Ledger stored alias_id=%s org=%s", alias_id, org_id)

    def lookup(self, org_id: str, alias_id: str) -> dict:
        """Retrieve and decrypt a PHI mapping.

        Args:
            org_id: Organisation identifier.
            alias_id: UUID string for the study alias.

        Returns:
            Decrypted PHI dict as returned by the Ledger.

        Raises:
            httpx.HTTPStatusError: On 404 (not found) or 5xx responses.
            httpx.TransportError: On network-level failures.
        """
        response = self._client.get(f"/internal/ledger/{org_id}/{alias_id}")
        response.raise_for_status()
        return response.json()

    def close(self) -> None:
        """Release the underlying connection pool."""
        self._client.close()

    def __enter__(self) -> "LedgerClient":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()
