
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select

from storage.models import AppSetting


class SettingRepository:

    async def all(self, session) -> dict[str, str]:
        rows = (await session.execute(select(AppSetting))).scalars().all()
        return {row.key: row.value for row in rows}

    async def replace(self, session, values: dict[str, str]) -> None:
        existing = {
            row.key: row
            for row in (await session.execute(select(AppSetting))).scalars().all()
        }
        for key, value in values.items():
            if value == "":
                if key in existing:
                    await session.delete(existing[key])
                continue
            row = existing.get(key)
            if row is None:
                session.add(
                    AppSetting(key=key, value=value, updated_at=_now())
                )
            else:
                row.value = value
                row.updated_at = _now()


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)
