"""Gateway configuration endpoints.

Endpoints:
    GET  /config/webhook-url  — return the current PACS Simulator webhook URL
    PATCH /config/webhook-url — update the PACS Simulator webhook URL
    GET  /config/auto-send    — return the current auto-send configuration
    PATCH /config/auto-send   — update the auto-send configuration

These endpoints are protected by JWT (admin dashboard access only).
GET is also used internally but always returns the cached in-process value,
so workers do not need to call it — they use the PACS_WEBHOOK_URL env var.
"""

import logging

import asyncpg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import auto_send_config, db, webhook_config
from ..dependencies import get_current_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/config", tags=["config"])


class WebhookUrlBody(BaseModel):
    webhook_url: str


class AutoSendBody(BaseModel):
    mode: str
    protocol: str = "cstore"
    destination_ae: str = ""
    destination_host: str = ""
    destination_port: int = 0
    destination_url: str = ""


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


@router.get("/auto-send", dependencies=[Depends(get_current_user)])
async def get_auto_send() -> dict:
    """Return the current auto-send configuration."""
    return auto_send_config.get()


@router.patch("/auto-send", dependencies=[Depends(get_current_user)])
async def patch_auto_send(
    body: AutoSendBody,
    pool: asyncpg.Pool = Depends(db.get_pool),
) -> dict:
    """Update the auto-send configuration.

    The change takes effect immediately (in-process cache updated) and is
    persisted to the database so it survives service restarts.

    Valid modes: "off", "same_pacs", "custom_pacs".
    """
    if body.mode not in auto_send_config.VALID_MODES:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid mode {body.mode!r}. Must be one of: {', '.join(auto_send_config.VALID_MODES)}",
        )
    if body.protocol not in auto_send_config.VALID_PROTOCOLS:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid protocol {body.protocol!r}. Must be one of: {', '.join(auto_send_config.VALID_PROTOCOLS)}",
        )
    # Format-only validation. The auto-send target is a trusted/on-prem hospital
    # PACS (often a private IP), so no SSRF host blocking here.
    if body.mode == "custom_pacs":
        if body.protocol == "dicomweb":
            if not body.destination_url or not body.destination_url.lower().startswith("https://"):
                raise HTTPException(
                    status_code=422,
                    detail="destination_url is required and must use HTTPS for dicomweb protocol",
                )
        else:  # cstore
            if not body.destination_host:
                raise HTTPException(status_code=422, detail="destination_host is required for custom_pacs cstore mode")
            if not 1 <= body.destination_port <= 65535:
                raise HTTPException(status_code=422, detail="destination_port must be between 1 and 65535")
            if len(body.destination_ae) > 16:
                raise HTTPException(status_code=422, detail="destination_ae must be at most 16 characters (DICOM AE title limit)")
    await auto_send_config.update(
        pool,
        body.mode,
        body.protocol,
        body.destination_ae,
        body.destination_host,
        str(body.destination_port),
        body.destination_url,
    )
    logger.info(
        "auto_send config updated: mode=%r protocol=%r ae=%r host=%r port=%r url=%r",
        body.mode,
        body.protocol,
        body.destination_ae,
        body.destination_host,
        body.destination_port,
        body.destination_url,
    )
    return auto_send_config.get()
