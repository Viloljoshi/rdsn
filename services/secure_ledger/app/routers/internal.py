"""Internal Ledger API — encrypted PHI storage and retrieval.

Endpoints:
    POST /internal/ledger/store      — encrypt and store a PHI↔alias_id mapping
    GET  /internal/ledger/{org_id}/{alias_id} — decrypt and return the PHI payload

No authentication on these endpoints — isolation is provided by the
`backend` Docker network (`internal: true`). A shared X-Internal-Secret
header can be added in Phase 11 for defence-in-depth.
"""

import asyncio
import json
import logging
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from shared.crypto import decrypt_phi, encrypt_phi

from ..config import LedgerSettings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/internal/ledger", tags=["ledger-internal"])


# ── Dependency functions ──────────────────────────────────────────────────────


def _get_pool(request: Request) -> asyncpg.Pool:
    return request.app.state.db_pool


def _get_settings(request: Request) -> LedgerSettings:
    return request.app.state.settings


# ── Request / response models ─────────────────────────────────────────────────


class StoreRequest(BaseModel):
    alias_id: UUID
    org_id: str
    phi_payload: dict


# ── Endpoints ─────────────────────────────────────────────────────────────────


@router.post("/store", status_code=status.HTTP_201_CREATED)
async def store_phi(
    body: StoreRequest,
    pool: asyncpg.Pool = Depends(_get_pool),
    settings: LedgerSettings = Depends(_get_settings),
) -> dict:
    """Encrypt phi_payload and store it under alias_id.

    Idempotent: a second call with the same alias_id is a no-op (ON CONFLICT
    DO NOTHING). The ciphertext is deterministically tied to the alias_id.
    Returns 201 regardless of whether a row was inserted or already existed.
    """
    key = settings.get_org_key(body.org_id)
    if key is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown org_id: {body.org_id!r}. "
                   "Ensure LEDGER_ORG_KEY_<ORG_ID_UPPER> is set.",
        )

    plaintext = json.dumps(body.phi_payload, ensure_ascii=False).encode("utf-8")
    ciphertext, nonce = encrypt_phi(plaintext, key)

    try:
        async with pool.acquire(timeout=5.0) as conn:
            await conn.execute(
                """
                INSERT INTO alias_mappings (alias_id, org_id, encrypted_phi, nonce)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (alias_id) DO NOTHING
                """,
                body.alias_id,
                body.org_id,
                ciphertext,
                nonce,
            )
    except asyncio.TimeoutError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable — try again shortly.",
        )

    logger.info(
        "Stored PHI mapping: org=%s alias_id=%s", body.org_id, body.alias_id
    )
    return {"status": "stored", "alias_id": str(body.alias_id)}


@router.get("/{org_id}/{alias_id}")
async def lookup_phi(
    org_id: str,
    alias_id: UUID,
    pool: asyncpg.Pool = Depends(_get_pool),
    settings: LedgerSettings = Depends(_get_settings),
) -> dict:
    """Decrypt and return the PHI payload for alias_id.

    Returns 404 if the alias_id does not exist OR belongs to a different org
    — prevents cross-org data leakage even if the caller guesses a valid UUID.
    """
    key = settings.get_org_key(org_id)
    if key is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown org_id: {org_id!r}.",
        )

    try:
        async with pool.acquire(timeout=5.0) as conn:
            row = await conn.fetchrow(
                """
                SELECT encrypted_phi, nonce
                FROM alias_mappings
                WHERE alias_id = $1 AND org_id = $2
                """,
                alias_id,
                org_id,
            )
    except asyncio.TimeoutError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable — try again shortly.",
        )

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Alias not found: {alias_id}",
        )

    plaintext = decrypt_phi(bytes(row["encrypted_phi"]), bytes(row["nonce"]), key)
    return json.loads(plaintext.decode("utf-8"))
