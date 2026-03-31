"""Tests for RequestContextMiddleware."""

import pytest
import structlog
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient

from shared.middleware import RequestContextMiddleware


def make_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)

    @app.get("/echo-context")
    async def echo_context() -> JSONResponse:
        ctx = structlog.contextvars.get_contextvars()
        return JSONResponse({"request_id": ctx.get("request_id"), "path": ctx.get("path")})

    return app


@pytest.mark.asyncio
async def test_middleware_sets_request_id_header():
    async with AsyncClient(
        transport=ASGITransport(app=make_app()), base_url="http://test"
    ) as client:
        response = await client.get("/echo-context")
    assert "X-Request-ID" in response.headers
    assert len(response.headers["X-Request-ID"]) == 36  # UUID4 format


@pytest.mark.asyncio
async def test_middleware_propagates_incoming_request_id():
    incoming_id = "my-correlation-id-1234"
    async with AsyncClient(
        transport=ASGITransport(app=make_app()), base_url="http://test"
    ) as client:
        response = await client.get("/echo-context", headers={"X-Request-ID": incoming_id})
    assert response.headers["X-Request-ID"] == incoming_id
    assert response.json()["request_id"] == incoming_id


@pytest.mark.asyncio
async def test_middleware_binds_path_to_context():
    async with AsyncClient(
        transport=ASGITransport(app=make_app()), base_url="http://test"
    ) as client:
        response = await client.get("/echo-context")
    assert response.json()["path"] == "/echo-context"


@pytest.mark.asyncio
async def test_middleware_clears_context_between_requests():
    """Context must not leak across sequential requests in the same worker."""
    app = make_app()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        r1 = await client.get("/echo-context", headers={"X-Request-ID": "req-one"})
        r2 = await client.get("/echo-context", headers={"X-Request-ID": "req-two"})

    assert r1.json()["request_id"] == "req-one"
    assert r2.json()["request_id"] == "req-two"
