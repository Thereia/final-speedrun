"""账号级级联删除的 SQL 唯一出处（10 张表 + 1 条读路径）。

原来这 11 条语句全在 ``services/account_service.py`` 里；搬到这里之后，service 只剩
事务边界、日志与对外形状。

事务边界仍由调用方掌握：方法第一个参数收 ``session``，仓库层不 open session、
不 commit。原因是注销必须让「先读 files 的路径 → 再按依赖顺序删那 10 张表」落在
**同一个事务**里：读和删分成两个事务，中间那次提交之后崩掉，磁盘上的文件就再没有
地方能查到（``storage.database.get_session`` 只在正常退出时 commit，所以这条边界
只能是 service 的 ``async with`` 块）。

删除按依赖顺序一条条执行，不依赖外键级联：``ON DELETE CASCADE`` 取决于建表时的 DDL，
历史库或手写迁移未必带着它；显式删除即使碰上已有的级联，也只是在已空的集合上再走
一遍，代价可以忽略。**顺序只写在下面唯一的方法里**：拆成「一条语句一个方法」之后，
这条顺序就没有地方安放了。

所有语句只按 username 过滤（``users`` 表用 ``username`` 列，其余表用 ``user_id``
列，两者存的是同一个字符串）。方法不接受任何「归属 id」，调用方也没有机会把别人的
数据带进来。

方言：这 11 条是最普通的 SELECT / DELETE，两种库上写法相同——没有 ``now()`` /
``ANY(...)`` / ``::`` 这类差别，所以本模块不 import ``storage.dialect``（约定见该模块
docstring）。

磁盘文件不在这里删：路径随返回值交给 API 层，等事务提交后再删，避免「库回滚了、
文件已经没了」。启动时的孤儿清扫仍可兜底。
"""

from __future__ import annotations

from sqlalchemy import text

# 注销前先取出磁盘路径：files 行删掉之后就没有地方能查到它们了。
FILE_PATHS_SQL = "SELECT id, file_path FROM files WHERE user_id = :username"

# 消息与生成记录直接挂在笔记本下：从叶子往上删。
MESSAGES_SQL = (
    "DELETE FROM messages WHERE notebook_id IN ("
    "  SELECT id FROM notebooks WHERE user_id = :username"
    ")"
)
GENERATION_RUNS_SQL = (
    "DELETE FROM generation_runs WHERE notebook_id IN ("
    "  SELECT id FROM notebooks WHERE user_id = :username"
    ")"
)
NOTEBOOK_FILES_SQL = (
    "DELETE FROM notebook_files WHERE notebook_id IN ("
    "  SELECT id FROM notebooks WHERE user_id = :username"
    ")"
)

# 切片按「该用户 files 的 id」删，而不是按 file_path / 用户名二次查询。
CHUNKS_SQL = (
    "DELETE FROM chunks WHERE file_id IN ("
    "  SELECT id FROM files WHERE user_id = :username"
    ")"
)

# 页图的行按同一批 files 删；图的**文件**由 API 层提交后用 remove_file_artifacts 删
# （那份会连带 pages/{file_id}/ 整个目录）。
PAGE_IMAGES_SQL = (
    "DELETE FROM page_images WHERE file_id IN ("
    "  SELECT id FROM files WHERE user_id = :username"
    ")"
)

FILES_SQL = "DELETE FROM files WHERE user_id = :username"
NOTEBOOKS_SQL = "DELETE FROM notebooks WHERE user_id = :username"

# 偏好（整份 Markdown）与复盘游标：显式删 + users.username 的 ON DELETE CASCADE
# 双保险。user_id 存的是 username，不是 users.id。
PREFERENCE_REVIEW_STATE_SQL = (
    "DELETE FROM preference_review_state WHERE user_id = :username"
)
PREFERENCE_DOCS_SQL = "DELETE FROM preference_docs WHERE user_id = :username"

USERS_SQL = "DELETE FROM users WHERE username = :username"


class UserRepository:
    """``users`` 与账号级级联删除的 SQL 仓库。

    方法名是领域操作（``delete_account``），不是「一条语句一个方法」的翻译层：
    这 11 条语句的**顺序**就是级联语义本身，拆开之后这条约束无处安放。
    """

    async def delete_account(self, session, username: str) -> list[str]:
        """删掉这个用户名下的全部行，返回它的磁盘文件路径（供提交后删除）。

        顺序：messages → generation_runs → notebook_files → chunks → page_images
        → files → notebooks → preference_review_state → preference_docs → users。
        先收集 files 的路径再删行：files 删掉之后就没有地方能查到它们了。

        删完 notebooks 之后 messages / generation_runs / notebook_files 必须是 0
        （显式删 + 外键双保险）；两张偏好表与 users 同样归零。

        返回的路径顺序就是库返回的顺序（本层不排序、不去重）：删哪些文件与顺序无关。
        """
        file_rows = (
            await session.execute(text(FILE_PATHS_SQL), {"username": username})
        ).all()
        file_paths = [row[1] for row in file_rows]

        params = {"username": username}

        # 消息与生成记录直接挂在笔记本下：从叶子往上删
        await session.execute(text(MESSAGES_SQL), params)
        await session.execute(text(GENERATION_RUNS_SQL), params)
        await session.execute(text(NOTEBOOK_FILES_SQL), params)
        await session.execute(text(CHUNKS_SQL), params)
        await session.execute(text(PAGE_IMAGES_SQL), params)
        await session.execute(text(FILES_SQL), params)
        await session.execute(text(NOTEBOOKS_SQL), params)
        await session.execute(text(PREFERENCE_REVIEW_STATE_SQL), params)
        await session.execute(text(PREFERENCE_DOCS_SQL), params)
        await session.execute(text(USERS_SQL), params)

        return file_paths
