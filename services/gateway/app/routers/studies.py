"""Studies router stub — all endpoints return 501 until Unit 8 implements them.

The stubs prevent 404s during incremental development. Unit 8 will replace
every 501 with a real implementation.
"""

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from ..dependencies import get_current_user

router = APIRouter(prefix="/studies", dependencies=[Depends(get_current_user)])


def _not_implemented() -> JSONResponse:
    """Return a fresh 501 response per call — avoids shared mutable state."""
    return JSONResponse(
        status_code=501,
        content={"error": {"code": "not_implemented", "message": "This endpoint is not yet implemented"}},
    )


@router.get("")
async def list_studies():
    return _not_implemented()


@router.get("/{alias_id}")
async def get_study(alias_id: str):
    return _not_implemented()


@router.get("/{alias_id}/anonymised")
async def download_anonymised(alias_id: str):
    return _not_implemented()


@router.post("/{alias_id}/restore")
async def upload_restore(alias_id: str):
    return _not_implemented()


@router.get("/{alias_id}/restored")
async def download_restored(alias_id: str):
    return _not_implemented()
