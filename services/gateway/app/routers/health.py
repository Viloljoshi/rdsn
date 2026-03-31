"""Health router for the gateway service.

No external dependency checks in Phase 1 — DB and Valkey probes are Phase 2.
"""

from fastapi import APIRouter

from shared.health import make_health_router

# Exposed as `health_router` for import in main.py
health_router: APIRouter = make_health_router("gateway")
