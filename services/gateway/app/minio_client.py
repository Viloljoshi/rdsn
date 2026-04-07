"""MinIO client singleton for the gateway.

Usage in lifespan:
    minio_client.init(settings.minio_endpoint, settings.minio_access_key,
                      settings.minio_secret_key, settings.minio_secure)

Usage in route handlers (via dependency injection):
    client: Minio = Depends(minio_client.get_client)
"""

from minio import Minio

_client: Minio | None = None


def init(endpoint: str, access_key: str, secret_key: str, secure: bool = False) -> None:
    global _client
    _client = Minio(endpoint, access_key=access_key, secret_key=secret_key, secure=secure)


def get_client() -> Minio:
    """FastAPI dependency — returns the active MinIO client.

    In tests, override this dependency to inject a mock client.
    """
    if _client is None:
        raise RuntimeError("MinIO client not initialised — ensure lifespan ran")
    return _client
