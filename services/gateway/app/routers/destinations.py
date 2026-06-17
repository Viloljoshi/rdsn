"""AI Destination management endpoints.

Endpoints:
    GET    /destinations             — list org destinations (credentials masked)
    POST   /destinations             — create destination (admin only)
    GET    /destinations/{id}        — get one destination
    PATCH  /destinations/{id}        — update destination (admin only)
    DELETE /destinations/{id}        — delete destination (admin only)
    POST   /destinations/{id}/test   — connectivity test (admin only)

Credentials (API keys, bearer tokens) are stored AES-256-GCM encrypted using the
CREDENTIALS_ENCRYPTION_KEY setting. Non-admin callers see "**REDACTED**" for
credentials and webhook_secret fields.

SSRF prevention: endpoint_url is validated to reject RFC 1918 private ranges,
loopback, link-local, and single-label hostnames. HTTP-only (non-HTTPS) URLs are
rejected for DICOMweb (STOW-RS) protocol.
"""

import base64
import ipaddress
import logging
import urllib.parse
from functools import lru_cache

import asyncpg
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from shared.crypto import decrypt_phi, encrypt_phi

from .. import db
from ..config import GatewaySettings
from ..dependencies import get_current_user, require_permission

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/destinations", tags=["destinations"])

_VALID_PROTOCOLS = frozenset({"dicomweb", "cstore"})
_VALID_RETURN_METHODS = frozenset({"webhook", "dicom_cstore", "poll", "none"})
_CREDENTIALS_REDACTED = "**REDACTED**"


# ── Settings helpers ──────────────────────────────────────────────────────────


@lru_cache(maxsize=1)
def _gateway_settings() -> GatewaySettings:
    return GatewaySettings()


def _encryption_key() -> bytes:
    """Return the 32-byte AES key decoded from the base64 setting."""
    return base64.b64decode(_gateway_settings().credentials_encryption_key)


# ── SSRF helpers ──────────────────────────────────────────────────────────────


def _is_ssrf_host(host: str) -> bool:
    """Return True if the host resolves to a private/loopback/internal address.

    Rejects:
    - RFC 1918 private ranges (10/8, 172.16/12, 192.168/16)
    - Loopback (127/8, ::1)
    - Link-local (169.254/16, fe80::/10)
    - Any reserved/unspecified address
    - 'localhost' hostname
    - Single-label hostnames (no dot — Docker-internal or local DNS)
    """
    if not host:
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
    except ValueError:
        host_lower = host.lower().rstrip(".")
        if host_lower == "localhost":
            return True
        if "." not in host_lower:
            return True  # single-label hostname
        return False


def _validate_endpoint(
    protocol: str,
    endpoint_url: str | None,
    host: str | None,
    *,
    allow_internal: bool = False,
) -> str | None:
    """Return a validation error message, or None if the endpoint is safe."""
    if protocol == "dicomweb":
        if not endpoint_url:
            return "endpoint_url is required for dicomweb protocol"
        if not endpoint_url.lower().startswith("https://"):
            return "endpoint_url must use HTTPS for dicomweb protocol"
        parsed = urllib.parse.urlparse(endpoint_url)
        if not allow_internal and _is_ssrf_host(parsed.hostname or ""):
            return "endpoint_url must not target a private, loopback, or internal address"
    elif protocol == "cstore":
        if not host:
            return "host is required for cstore protocol"
        if not allow_internal and _is_ssrf_host(host):
            return "host must not target a private, loopback, or internal address"
    return None


# ── Pydantic models ───────────────────────────────────────────────────────────


class DestinationCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    protocol: str
    endpoint_url: str | None = None
    ae_title: str | None = Field(None, max_length=16)
    host: str | None = None
    port: int | None = Field(None, ge=1, le=65535)
    credentials: str | None = None
    retry_max: int = Field(3, ge=0, le=10)
    retry_backoff_seconds: int = Field(30, ge=5, le=3600)
    result_timeout_hours: int = Field(24, ge=1, le=8760)
    return_method: str | None = None
    expected_result_format: str = Field("auto", max_length=100)
    webhook_secret: str | None = None
    tls_required: bool = True
    enabled: bool = True


class DestinationPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    protocol: str | None = None
    endpoint_url: str | None = None
    ae_title: str | None = Field(None, max_length=16)
    host: str | None = None
    port: int | None = Field(None, ge=1, le=65535)
    credentials: str | None = None
    retry_max: int | None = Field(None, ge=0, le=10)
    retry_backoff_seconds: int | None = Field(None, ge=5, le=3600)
    result_timeout_hours: int | None = Field(None, ge=1, le=8760)
    return_method: str | None = None
    expected_result_format: str | None = Field(None, max_length=100)
    webhook_secret: str | None = None
    tls_required: bool | None = None
    enabled: bool | None = None


# ── Helpers ───────────────────────────────────────────────────────────────────


def _err(code: str, message: str) -> dict:
    return {"error": {"code": code, "message": message}}


def _row_to_dict(row: asyncpg.Record) -> dict:
    return dict(row)


def _mask_destination(row: dict, is_admin: bool) -> dict:
    """Return a response-safe destination dict.

    Admins receive decrypted credentials. Non-admins see "**REDACTED**".
    Nonce columns are always omitted from responses.
    """
    key = _encryption_key()

    def _decrypt_field(enc_col, nonce_col) -> str:
        ciphertext = row.get(enc_col)
        nonce = row.get(nonce_col)
        if is_admin and ciphertext and nonce:
            try:
                return decrypt_phi(bytes(ciphertext), bytes(nonce), key).decode()
            except Exception:
                pass
        return _CREDENTIALS_REDACTED

    return {
        "id": row["id"],
        "org_id": row["org_id"],
        "name": row["name"],
        "protocol": row["protocol"],
        "endpoint_url": row["endpoint_url"],
        "ae_title": row["ae_title"],
        "host": row["host"],
        "port": row["port"],
        "retry_max": row["retry_max"],
        "retry_backoff_seconds": row["retry_backoff_seconds"],
        "result_timeout_hours": row["result_timeout_hours"],
        "return_method": row["return_method"],
        "expected_result_format": row["expected_result_format"],
        "tls_required": row["tls_required"],
        "enabled": row["enabled"],
        "credentials": _decrypt_field("encrypted_credentials", "credentials_nonce"),
        "webhook_secret": _decrypt_field("webhook_secret_encrypted", "webhook_secret_nonce"),
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        "updated_at": row["updated_at"].isoformat() if row.get("updated_at") else None,
    }


# ── Endpoints ─────────────────────────────────────────────────────────────────


@router.get("")
async def list_destinations(
    user: dict = Depends(get_current_user),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> dict:
    """List all destinations for the caller's org."""
    org_id = user["org_id"]
    is_admin = user.get("role") == "admin"

    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, org_id, name, protocol, endpoint_url, ae_title, host, port,
                   encrypted_credentials, credentials_nonce,
                   retry_max, retry_backoff_seconds, result_timeout_hours,
                   return_method, expected_result_format, tls_required, enabled,
                   webhook_secret_encrypted, webhook_secret_nonce,
                   created_at, updated_at
            FROM ai_destinations
            WHERE org_id = $1
            ORDER BY created_at ASC
            """,
            org_id,
        )

    return {"destinations": [_mask_destination(dict(r), is_admin) for r in rows]}


@router.post("", status_code=201)
async def create_destination(
    body: DestinationCreate,
    user: dict = Depends(require_permission("destinations:create")),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> JSONResponse:
    """Create a new AI destination (admin only).

    Validates protocol, SSRF safety of the endpoint, and TLS requirements.
    Credentials are stored AES-256-GCM encrypted.
    """
    org_id = user["org_id"]

    if body.protocol not in _VALID_PROTOCOLS:
        return JSONResponse(
            status_code=422,
            content=_err("invalid_protocol", f"protocol must be one of: {', '.join(sorted(_VALID_PROTOCOLS))}"),
        )

    if body.return_method is not None and body.return_method not in _VALID_RETURN_METHODS:
        return JSONResponse(
            status_code=422,
            content=_err("invalid_return_method", f"return_method must be one of: {', '.join(sorted(_VALID_RETURN_METHODS))}"),
        )

    endpoint_err = _validate_endpoint(
        body.protocol, body.endpoint_url, body.host,
        allow_internal=_gateway_settings().allow_internal_destinations,
    )
    if endpoint_err:
        return JSONResponse(status_code=422, content=_err("invalid_endpoint", endpoint_err))

    key = _encryption_key()

    encrypted_credentials: bytes | None = None
    credentials_nonce: bytes | None = None
    if body.credentials:
        encrypted_credentials, credentials_nonce = encrypt_phi(body.credentials.encode(), key)

    webhook_secret_encrypted: bytes | None = None
    webhook_secret_nonce: bytes | None = None
    if body.webhook_secret:
        webhook_secret_encrypted, webhook_secret_nonce = encrypt_phi(body.webhook_secret.encode(), key)

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO ai_destinations (
                org_id, name, protocol, endpoint_url, ae_title, host, port,
                encrypted_credentials, credentials_nonce,
                retry_max, retry_backoff_seconds, result_timeout_hours,
                return_method, expected_result_format, tls_required, enabled,
                webhook_secret_encrypted, webhook_secret_nonce
            ) VALUES (
                $1, $2, $3, $4, $5, $6, $7,
                $8, $9,
                $10, $11, $12,
                $13, $14, $15, $16,
                $17, $18
            )
            RETURNING id, org_id, name, protocol, endpoint_url, ae_title, host, port,
                      encrypted_credentials, credentials_nonce,
                      retry_max, retry_backoff_seconds, result_timeout_hours,
                      return_method, expected_result_format, tls_required, enabled,
                      webhook_secret_encrypted, webhook_secret_nonce,
                      created_at, updated_at
            """,
            org_id, body.name, body.protocol, body.endpoint_url, body.ae_title,
            body.host, body.port,
            encrypted_credentials, credentials_nonce,
            body.retry_max, body.retry_backoff_seconds, body.result_timeout_hours,
            body.return_method, body.expected_result_format, body.tls_required, body.enabled,
            webhook_secret_encrypted, webhook_secret_nonce,
        )

    logger.info("Created destination id=%d org=%s protocol=%s", row["id"], org_id, body.protocol)
    return JSONResponse(status_code=201, content=_mask_destination(dict(row), is_admin=True))


@router.get("/{destination_id}")
async def get_destination(
    destination_id: int,
    user: dict = Depends(get_current_user),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> JSONResponse:
    """Return one destination. Credentials masked for non-admin callers."""
    org_id = user["org_id"]
    is_admin = user.get("role") == "admin"

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, org_id, name, protocol, endpoint_url, ae_title, host, port,
                   encrypted_credentials, credentials_nonce,
                   retry_max, retry_backoff_seconds, result_timeout_hours,
                   return_method, expected_result_format, tls_required, enabled,
                   webhook_secret_encrypted, webhook_secret_nonce,
                   created_at, updated_at
            FROM ai_destinations
            WHERE id = $1 AND org_id = $2
            """,
            destination_id, org_id,
        )

    if row is None:
        return JSONResponse(status_code=404, content=_err("not_found", "Destination not found"))

    return JSONResponse(content=_mask_destination(dict(row), is_admin))


@router.patch("/{destination_id}")
async def update_destination(
    destination_id: int,
    body: DestinationPatch,
    user: dict = Depends(require_permission("destinations:edit")),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> JSONResponse:
    """Update a destination (admin only). Only supplied fields are changed."""
    org_id = user["org_id"]

    async with pool.acquire() as conn:
        existing = await conn.fetchrow(
            """
            SELECT id, protocol, endpoint_url, host
            FROM ai_destinations
            WHERE id = $1 AND org_id = $2
            """,
            destination_id, org_id,
        )

    if existing is None:
        return JSONResponse(status_code=404, content=_err("not_found", "Destination not found"))

    # Determine effective protocol for endpoint validation
    effective_protocol = body.protocol if body.protocol is not None else existing["protocol"]
    effective_url = body.endpoint_url if body.endpoint_url is not None else existing["endpoint_url"]
    effective_host = body.host if body.host is not None else existing["host"]

    if body.protocol is not None and body.protocol not in _VALID_PROTOCOLS:
        return JSONResponse(
            status_code=422,
            content=_err("invalid_protocol", f"protocol must be one of: {', '.join(sorted(_VALID_PROTOCOLS))}"),
        )

    if body.return_method is not None and body.return_method not in _VALID_RETURN_METHODS:
        return JSONResponse(
            status_code=422,
            content=_err("invalid_return_method", f"return_method must be one of: {', '.join(sorted(_VALID_RETURN_METHODS))}"),
        )

    # Re-validate endpoint if protocol, url, or host changed
    if body.protocol is not None or body.endpoint_url is not None or body.host is not None:
        endpoint_err = _validate_endpoint(
            effective_protocol, effective_url, effective_host,
            allow_internal=_gateway_settings().allow_internal_destinations,
        )
        if endpoint_err:
            return JSONResponse(status_code=422, content=_err("invalid_endpoint", endpoint_err))

    key = _encryption_key()

    # Build the SET clause dynamically for only the supplied fields
    updates: list[str] = []
    params: list = []
    param_idx = 1

    def _add(col: str, val) -> None:
        nonlocal param_idx
        updates.append(f"{col} = ${param_idx}")
        params.append(val)
        param_idx += 1

    if body.name is not None:
        _add("name", body.name)
    if body.protocol is not None:
        _add("protocol", body.protocol)
    if body.endpoint_url is not None:
        _add("endpoint_url", body.endpoint_url)
    if body.ae_title is not None:
        _add("ae_title", body.ae_title)
    if body.host is not None:
        _add("host", body.host)
    if body.port is not None:
        _add("port", body.port)
    if body.retry_max is not None:
        _add("retry_max", body.retry_max)
    if body.retry_backoff_seconds is not None:
        _add("retry_backoff_seconds", body.retry_backoff_seconds)
    if body.result_timeout_hours is not None:
        _add("result_timeout_hours", body.result_timeout_hours)
    if body.return_method is not None:
        _add("return_method", body.return_method)
    if body.expected_result_format is not None:
        _add("expected_result_format", body.expected_result_format)
    if body.tls_required is not None:
        _add("tls_required", body.tls_required)
    if body.enabled is not None:
        _add("enabled", body.enabled)

    if body.credentials is not None:
        enc, nonce = encrypt_phi(body.credentials.encode(), key)
        _add("encrypted_credentials", enc)
        _add("credentials_nonce", nonce)

    if body.webhook_secret is not None:
        enc, nonce = encrypt_phi(body.webhook_secret.encode(), key)
        _add("webhook_secret_encrypted", enc)
        _add("webhook_secret_nonce", nonce)

    if not updates:
        # Nothing to update — return current state
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT id, org_id, name, protocol, endpoint_url, ae_title, host, port,
                       encrypted_credentials, credentials_nonce,
                       retry_max, retry_backoff_seconds, result_timeout_hours,
                       return_method, expected_result_format, tls_required, enabled,
                       webhook_secret_encrypted, webhook_secret_nonce,
                       created_at, updated_at
                FROM ai_destinations WHERE id = $1 AND org_id = $2
                """,
                destination_id, org_id,
            )
        return JSONResponse(content=_mask_destination(dict(row), is_admin=True))

    set_clause = ", ".join(updates)
    params += [destination_id, org_id]
    id_param = param_idx
    org_param = param_idx + 1

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            f"""
            UPDATE ai_destinations
            SET {set_clause}, updated_at = now()
            WHERE id = ${id_param} AND org_id = ${org_param}
            RETURNING id, org_id, name, protocol, endpoint_url, ae_title, host, port,
                      encrypted_credentials, credentials_nonce,
                      retry_max, retry_backoff_seconds, result_timeout_hours,
                      return_method, expected_result_format, tls_required, enabled,
                      webhook_secret_encrypted, webhook_secret_nonce,
                      created_at, updated_at
            """,
            *params,
        )

    logger.info("Updated destination id=%d org=%s", destination_id, org_id)
    return JSONResponse(content=_mask_destination(dict(row), is_admin=True))


@router.delete("/{destination_id}", status_code=204)
async def delete_destination(
    destination_id: int,
    user: dict = Depends(require_permission("destinations:delete")),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> JSONResponse:
    """Delete a destination (admin only).

    Returns 404 if the destination does not exist or belongs to a different org.
    """
    org_id = user["org_id"]

    async with pool.acquire() as conn:
        result = await conn.execute(
            "DELETE FROM ai_destinations WHERE id = $1 AND org_id = $2",
            destination_id, org_id,
        )

    deleted = int(result.split()[-1])
    if deleted == 0:
        return JSONResponse(status_code=404, content=_err("not_found", "Destination not found"))

    logger.info("Deleted destination id=%d org=%s", destination_id, org_id)
    return JSONResponse(status_code=204, content=None)


@router.post("/{destination_id}/test")
async def test_destination(
    destination_id: int,
    user: dict = Depends(require_permission("destinations:edit")),
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> JSONResponse:
    """Attempt a lightweight connectivity check against the configured endpoint.

    DICOMweb/REST: HTTP HEAD request.
    C-STORE: not yet implemented (returns not_supported).

    Returns 200 with {"reachable": true/false, "message": "..."}.
    Connectivity failures return 200 with reachable=false, not 4xx/5xx.
    """
    import httpx

    org_id = user["org_id"]

    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, protocol, endpoint_url, host, port FROM ai_destinations WHERE id = $1 AND org_id = $2",
            destination_id, org_id,
        )

    if row is None:
        return JSONResponse(status_code=404, content=_err("not_found", "Destination not found"))

    protocol = row["protocol"]

    if protocol == "dicomweb":
        url = row["endpoint_url"]
        if not url:
            return JSONResponse(
                content={"reachable": False, "message": "No endpoint_url configured"},
            )
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.head(url)
            return JSONResponse(
                content={
                    "reachable": resp.status_code < 500,
                    "message": f"HTTP {resp.status_code}",
                }
            )
        except Exception as exc:
            return JSONResponse(content={"reachable": False, "message": str(exc)})

    # cstore — C-ECHO not yet implemented
    return JSONResponse(
        content={"reachable": None, "message": "Connectivity test not supported for cstore protocol"}
    )
