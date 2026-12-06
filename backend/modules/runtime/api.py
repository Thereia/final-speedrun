
from __future__ import annotations

from fastapi import APIRouter

from modules.auth.gate import AUTH_ENABLED, current_username

router = APIRouter(tags=["runtime"])


@router.get("/runtime")
async def runtime() -> dict:
    return {
        "auth_enabled": AUTH_ENABLED,
        "username": current_username(),
    }
