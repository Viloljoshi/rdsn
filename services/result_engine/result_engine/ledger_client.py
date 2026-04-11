"""HTTP client for the Secure Ledger internal API."""

import logging

import httpx

logger = logging.getLogger(__name__)


class LedgerClient:
    """Synchronous HTTP client for the Secure Ledger service."""

    def __init__(self, base_url: str, timeout: float = 10.0) -> None:
        self._client = httpx.Client(base_url=base_url, timeout=timeout)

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
        self._client.close()

    def __enter__(self) -> "LedgerClient":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()
