"""Auth proxy router — forwards POST /auth/token to the internal auth service.

The auth service has no published port and is not on the frontend network.
The gateway is the single external ingress: the dashboard calls
NEXT_PUBLIC_API_URL/auth/token which routes here, then here to the auth service.

This router is intentionally NOT protected by JWT middleware (it's the login
endpoint — attaching a JWT dependency here would make login impossible).
"""

import httpx
from fastapi import APIRouter, HTTPException, Request, Response

from ..config import GatewaySettings

router = APIRouter()


@router.post("/auth/token")
async def proxy_auth_token(request: Request) -> Response:
    """Forward the login request to the internal auth service verbatim."""
    settings = GatewaySettings()
    body = await request.body()
    headers = {
        "Content-Type": request.headers.get("Content-Type", "application/x-www-form-urlencoded"),
    }
    async with httpx.AsyncClient() as client:
        try:
            upstream = await client.post(
                f"{settings.auth_service_url}/auth/token",
                content=body,
                headers=headers,
                timeout=10.0,
            )
        except httpx.RequestError as exc:
            raise HTTPException(status_code=503, detail="Auth service unavailable") from exc

    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        headers={"Content-Type": upstream.headers.get("Content-Type", "application/json")},
    )
