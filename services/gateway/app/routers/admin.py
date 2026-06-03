"""Admin router — demo-environment tooling.

Endpoints:
    POST /admin/demo-reset — wipe all study state for a clean demo re-run.

This router is guarded by the ``require_demo_mode`` dependency. Every route
here 404s unless the gateway is started with ``DEMO_MODE=true``. Do not add
production-facing endpoints to this router.
"""

import logging

import asyncpg
import redis
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from minio import Minio
from minio.error import S3Error

import shared.queue_names as _qn
from .. import db, minio_client, redis_client
from ..dependencies import get_current_user, require_demo_mode

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/admin",
    dependencies=[Depends(require_demo_mode), Depends(get_current_user)],
)

# All three MinIO buckets that contain study objects.
_STUDY_BUCKETS = ("originals", "anonymised", "processed")

# All queue names defined in shared.queue_names — iterated so new queues
# added to the module are automatically included in the reset.
_ALL_QUEUES: list[str] = [
    v for k, v in vars(_qn).items()
    if not k.startswith("_") and isinstance(v, str)
]


@router.post("/demo-reset")
async def demo_reset(
    pool: asyncpg.Pool = Depends(db.get_pool),
    r: redis.Redis = Depends(redis_client.get_client),
    minio: Minio = Depends(minio_client.get_client),
) -> JSONResponse:
    """Wipe all study state so the same study can be re-sent in a demo.

    Cleanup order:
      1. Redis — flush all job queues (stops new work from being dequeued)
      2. Postgres — TRUNCATE studies + alias_mappings (invalidates in-flight jobs)
      3. MinIO — remove all objects from originals/, anonymised/, processed/
         (buckets themselves are preserved so dicom-scp can write immediately)

    Each store is attempted independently. Partial success is returned as 200
    with per-store status. Only if all three fail is 500 returned.

    Workers mid-flight will fail-soft on their next DB/MinIO access; no drain
    wait is performed (acceptable for a demo tool).
    """
    result: dict[str, str] = {}

    # ── 1. Redis: DEL all pipeline queues ─────────────────────────────────────
    try:
        if _ALL_QUEUES:
            r.delete(*_ALL_QUEUES)
        result["redis"] = "ok"
    except Exception as exc:
        logger.exception("demo_reset: redis flush failed")
        result["redis"] = f"error: {exc}"

    # ── 2. Postgres: TRUNCATE study state tables ───────────────────────────────
    try:
        async with pool.acquire() as conn:
            await conn.execute(
                "TRUNCATE studies, alias_mappings RESTART IDENTITY"
            )
        result["db"] = "ok"
    except Exception as exc:
        logger.exception("demo_reset: postgres truncate failed")
        result["db"] = f"error: {exc}"

    # ── 3. MinIO: remove all objects in the three study buckets ───────────────
    minio_errors: list[str] = []
    try:
        for bucket in _STUDY_BUCKETS:
            try:
                objects = minio.list_objects(bucket, recursive=True)
                delete_iter = (
                    _make_delete_object(obj.object_name)
                    for obj in objects
                )
                for err in minio.remove_objects(bucket, delete_iter):
                    minio_errors.append(f"{bucket}/{err.object_name}: {err.message}")
            except S3Error as exc:
                minio_errors.append(f"{bucket}: {exc}")
        result["minio"] = "ok" if not minio_errors else f"partial: {'; '.join(minio_errors[:3])}"
    except Exception as exc:
        logger.exception("demo_reset: minio purge failed")
        result["minio"] = f"error: {exc}"

    logger.info("demo_reset_completed", extra={"result": result})

    all_failed = all(v.startswith("error") for v in result.values())
    status_code = 500 if all_failed else 200
    return JSONResponse(content={"reset": result}, status_code=status_code)


def _make_delete_object(name: str):
    """Return a minio.deleteobjects.DeleteObject for the given object name."""
    from minio.deleteobjects import DeleteObject
    return DeleteObject(name)
