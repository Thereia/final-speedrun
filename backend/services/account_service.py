"""账号设置的数据侧：注销账号。

SQL 全在 ``storage/user_repository.py``（级联顺序也写在那里，那是它的正确性依据）；
这里只剩事务边界、日志与对外形状。``storage.database.get_session`` 只在正常退出时
commit，所以「读 files 路径 + 删这 10 张表」是同一个事务，中途失败整笔回滚。

磁盘文件不在这里删：路径随返回值交给 API 层，等事务提交后再删，避免「库回滚了、
文件已经没了」。启动时的孤儿清扫仍可兜底。
"""

from __future__ import annotations

import structlog

from storage.database import get_session
from storage.user_repository import UserRepository

logger = structlog.get_logger()


class AccountService:
    """账号级操作的数据访问层。"""

    def __init__(self, session_factory=get_session) -> None:
        self._session = session_factory
        self._users = UserRepository()

    async def delete_account(self, *, username: str) -> list[str]:
        """删除该用户的全部数据，返回待从磁盘删除的 file_path 列表。

        事务边界在这里：``async with`` 正常退出才提交；级联中途抛错时
        ``get_session`` 自己 rollback 并把异常原样抛出去（调用方看到的时机不变）。
        """
        async with self._session() as session:
            file_paths = await self._users.delete_account(session, username)

        logger.info(
            "account_deleted", username=username, files_removed=len(file_paths)
        )
        return file_paths


# 进程级单例：无状态，HTTP 层直接复用
account_service = AccountService()
