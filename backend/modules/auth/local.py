
from __future__ import annotations

LOCAL_USERNAME = "local"


async def get_local_user() -> str:
    return LOCAL_USERNAME


async def get_local_claims() -> dict:
    return {"sub": LOCAL_USERNAME, "type": "access"}
