
from __future__ import annotations

from config import is_local_mode

AUTH_ENABLED = not is_local_mode()

if AUTH_ENABLED:
    from modules.auth.dependencies import check_account_state, get_current_claims, get_current_user
else:
    from modules.auth.local import LOCAL_USERNAME, get_local_claims as get_current_claims, get_local_user as get_current_user


def current_username() -> str | None:
    return LOCAL_USERNAME if not AUTH_ENABLED else None


__all__ = [
    "AUTH_ENABLED",
    "get_current_user",
    "get_current_claims",
    "current_username",
]
