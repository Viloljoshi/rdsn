"""Gateway configuration endpoints.

Endpoints:
    GET  /config/webhook-url  — return the current PACS Simulator webhook URL
    PATCH /config/webhook-url — update the PACS Simulator webhook URL

These endpoints are protected by JWT (admin dashboard access only).
GET is also used internally but always returns the cached in-process value,
so workers do not need to call it — they use the PACS_WEBHOOK_URL env var.
"""

import logging

import asyncpg
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .. import db, webhook_config
from ..dependencies import get_current_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/config", tags=["config"])


class WebhookUrlBody(BaseModel):
    webhook_url: str


@router.get("/webhook-url", dependencies=[Depends(get_current_user)])
async def get_webhook_url() -> dict:
    """Return the current PACS Simulator webhook URL."""
    return {"webhook_url": webhook_config.get()}


@router.patch("/webhook-url", dependencies=[Depends(get_current_user)])
async def patch_webhook_url(
    body: WebhookUrlBody,
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> dict:
    """Update the PACS Simulator webhook URL.

    The change takes effect immediately (in-process cache updated) and is
    persisted to the database so it survives service restarts.
    """
    await webhook_config.update(pool, body.webhook_url)
    logger.info("webhook_url updated to %r", body.webhook_url)
    return {"webhook_url": body.webhook_url}
