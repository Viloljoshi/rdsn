"""Tests for the health router factory."""

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from shared.health import make_health_router


def make_app(service_name: str = "test", checks=None) -> FastAPI:
    app = FastAPI()
    app.include_router(make_health_router(service_name, checks))
    return app


@pytest.mark.asyncio
async def test_liveness_returns_ok():
    async with AsyncClient(
        transport=ASGITransport(app=make_app("test")), base_url="http://test"
    ) as client:
        response = await client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "test"}


@pytest.mark.asyncio
async def test_readiness_no_checks_returns_200():
    async with AsyncClient(
        transport=ASGITransport(app=make_app("test")), base_url="http://test"
    ) as client:
        response = await client.get("/health/ready")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["service"] == "test"
    assert "checks" not in data


@pytest.mark.asyncio
async def test_readiness_failing_check_returns_503():
    async def bad_check() -> bool:
        raise RuntimeError("db is down")

    app = make_app("test", checks={"db": bad_check})
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/health/ready")
    assert response.status_code == 503
    data = response.json()
    assert data["status"] == "degraded"
    assert data["checks"]["db"] is False


@pytest.mark.asyncio
async def test_readiness_mixed_checks_returns_503():
    async def ok_check() -> bool:
        return True

    async def bad_check() -> bool:
        return False

    app = make_app("test", checks={"db": ok_check, "cache": bad_check})
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/health/ready")
    assert response.status_code == 503
    data = response.json()
    assert data["checks"]["db"] is True
    assert data["checks"]["cache"] is False
