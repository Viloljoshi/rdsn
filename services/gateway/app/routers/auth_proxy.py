"""Auth proxy router — forwards POST /auth/token to the internal auth service.

The auth service has no published port and is not on the frontend network.
The gateway is the single external ingress: the dashboard calls
NEXT_PUBLIC_API_URL/auth/token which routes here, then here to the auth service.

This router is intentionally NOT protected by JWT middleware (it's the login
endpoint — attaching a JWT dependency here would make login impossible).
"""

from functools import lru_cache

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response

from ..config import GatewaySettings

router = APIRouter()

# Headers from the upstream auth response that are safe to forward to the client.
# Explicitly allowlisted — never blindly forward hop-by-hop headers.
_FORWARD_RESPONSE_HEADERS = frozenset(
    {"content-type", "www-authenticate", "retry-after", "x-request-id"}
)


@lru_cache(maxsize=1)
def _get_settings() -> GatewaySettings:
    return GatewaySettings()


@router.post("/auth/token")
async def proxy_auth_token(
    request: Request,
    settings: GatewaySettings = Depends(_get_settings),
) -> Response:
    """Forward the login request to the internal auth service verbatim."""
    body = await request.body()
    # Hardcode Content-Type — /auth/token only accepts form-encoded bodies.
    # Forwarding the client's Content-Type would allow content-type confusion
    # that leaks auth service internals via 422 validation errors.
    async with httpx.AsyncClient() as client:
        try:
            upstream = await client.post(
                f"{settings.auth_service_url}/auth/token",
                content=body,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=10.0,
            )
        except httpx.RequestError as exc:
            raise HTTPException(status_code=503, detail="Auth service unavailable") from exc

    forward_headers = {
        k: v for k, v in upstream.headers.items()
        if k.lower() in _FORWARD_RESPONSE_HEADERS
    }
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        headers=forward_headers,
    )


@router.get("/auth/invite/{token}")
async def proxy_get_invite(
    token: str,
    settings: GatewaySettings = Depends(_get_settings),
) -> Response:
    """Public: validate an invite token (proxied to the auth service)."""
    async with httpx.AsyncClient() as client:
        try:
            upstream = await client.get(
                f"{settings.auth_service_url}/auth/invite/{token}", timeout=10.0,
            )
        except httpx.RequestError as exc:
            raise HTTPException(status_code=503, detail="Auth service unavailable") from exc
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        headers={"content-type": upstream.headers.get("content-type", "application/json")},
    )


@router.post("/auth/invite/{token}")
async def proxy_accept_invite(
    token: str,
    request: Request,
    settings: GatewaySettings = Depends(_get_settings),
) -> Response:
    """Public: set a password to accept an invite (proxied to the auth service)."""
    body = await request.body()
    async with httpx.AsyncClient() as client:
        try:
            upstream = await client.post(
                f"{settings.auth_service_url}/auth/invite/{token}",
                content=body,
                headers={"Content-Type": "application/json"},
                timeout=10.0,
            )
        except httpx.RequestError as exc:
            raise HTTPException(status_code=503, detail="Auth service unavailable") from exc
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        headers={"content-type": upstream.headers.get("content-type", "application/json")},
    )
