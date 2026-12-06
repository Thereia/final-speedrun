"""``app_settings`` 表的读写。

只做两件事：整表读出来、按名字批写。**不做校验**——哪些名字能写、值怎么处理，
在 ``services/settings_service.py`` 的白名单里定；仓库层不认识业务含义，和
其它仓库同一个口径（首参 session，不 open、不 commit）。
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select

from storage.models import AppSetting


class SettingRepository:
    """``app_settings``：运行时配置的持久化。"""

    async def all(self, session) -> dict[str, str]:
        """整表读成字典。行数是个位数，不分页、不加过滤。"""
        rows = (await session.execute(select(AppSetting))).scalars().all()
        return {row.key: row.value for row in rows}

    async def replace(self, session, values: dict[str, str]) -> None:
        """把给定的名字写成新值；**值传空串等于删掉这一行**（回落到 .env）。

        用「逐条 upsert」而不是先清空再插入：清空会让「只改了 chat_model」的那次
        提交把别的 key 一起抹掉，而调用方并不知道自己没传的那些字段。
        """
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
    """写入时刻。naive UTC，与项目里其它 datetime 列的约定一致。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)
