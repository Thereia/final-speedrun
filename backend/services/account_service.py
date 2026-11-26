"""账号设置的数据侧：注销账号时的显式清理。

删除按依赖顺序一条条执行，不依赖外键级联：ON DELETE CASCADE 取决于建表时的
DDL，历史库或手写迁移未必带着它；显式删除即使碰上已有的级联，也只是在已空的
集合上再走一遍，代价可以忽略。

会话层合并进笔记本之后，级联链短了一节：messages / generation_runs 直接挂在
notebooks 下（同一条 SQL 用子查询取本用户的 notebook id），不再经过 conversations。

所有语句只按 username 过滤。方法不接受任何「归属 id」，调用方也没有机会
把别人的数据带进来。

磁盘文件不在这里删：路径随返回值交给 API 层，等事务提交后再删，避免
「库回滚了、文件已经没了」。启动时的孤儿清扫仍可兜底。
"""

from __future__ import annotations

import structlog
from sqlalchemy import text

from storage.database import get_session

logger = structlog.get_logger()


class AccountService:
    """账号级操作的数据访问层。"""

    def __init__(self, session_factory=get_session) -> None:
        self._session = session_factory

    async def delete_account(self, *, username: str) -> list[str]:
        """删除该用户的全部数据，返回待从磁盘删除的 file_path 列表。

        顺序：messages → generation_runs → notebook_files → chunks → files
        → notebooks → preference_review_state → preference_docs → users。
        先收集 files 的路径再删行：files 删掉之后就没有地方能查到它们了。

        删完 notebooks 之后 messages / generation_runs / notebook_files 必须是 0
        （显式删 + 外键双保险）；两张偏好表与 users 同样归零。
        """
        async with self._session() as session:
            file_rows = (
                await session.execute(
                    text(
                        "SELECT id, file_path FROM files WHERE user_id = :username"
                    ),
                    {"username": username},
                )
            ).all()
            file_paths = [row[1] for row in file_rows]

            params = {"username": username}

            # 消息与生成记录直接挂在笔记本下：从叶子往上删
            await session.execute(
                text(
                    "DELETE FROM messages WHERE notebook_id IN ("
                    "  SELECT id FROM notebooks WHERE user_id = :username"
                    ")"
                ),
                params,
            )
            await session.execute(
                text(
                    "DELETE FROM generation_runs WHERE notebook_id IN ("
                    "  SELECT id FROM notebooks WHERE user_id = :username"
                    ")"
                ),
                params,
            )
            await session.execute(
                text(
                    "DELETE FROM notebook_files WHERE notebook_id IN ("
                    "  SELECT id FROM notebooks WHERE user_id = :username"
                    ")"
                ),
                params,
            )
            # 切片按「该用户 files 的 id」删，而不是按 file_path/用户名二次查询
            await session.execute(
                text(
                    "DELETE FROM chunks WHERE file_id IN ("
                    "  SELECT id FROM files WHERE user_id = :username"
                    ")"
                ),
                params,
            )
            # 页图的行按同一批 files 删；图的**文件**由 API 层提交后用
            # remove_file_artifacts 删（那份会连带 pages/{file_id}/ 整个目录）
            await session.execute(
                text(
                    "DELETE FROM page_images WHERE file_id IN ("
                    "  SELECT id FROM files WHERE user_id = :username"
                    ")"
                ),
                params,
            )
            await session.execute(
                text("DELETE FROM files WHERE user_id = :username"), params
            )
            await session.execute(
                text("DELETE FROM notebooks WHERE user_id = :username"), params
            )
            # 偏好（整份 Markdown）与复盘游标：显式删 + users.username 的
            # ON DELETE CASCADE 双保险。user_id 存的是 username，不是 users.id。
            await session.execute(
                text("DELETE FROM preference_review_state WHERE user_id = :username"),
                params,
            )
            await session.execute(
                text("DELETE FROM preference_docs WHERE user_id = :username"), params
            )
            await session.execute(
                text("DELETE FROM users WHERE username = :username"), params
            )

        logger.info(
            "account_deleted", username=username, files_removed=len(file_paths)
        )
        return file_paths


# 进程级单例：无状态，HTTP 层直接复用
account_service = AccountService()
