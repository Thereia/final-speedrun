"""files / notebook_files / chunks / page_images 的 SQL 唯一出处。

原来这些语句散在 ``services/file_service.py``、``services/file_store.py`` 与
``parsers/ingestion.py`` 里；搬到这里之后，那三处只做参数校验、事务编排、日志、
错误映射与磁盘操作，不再拼 SQL。

事务边界仍由调用方掌握：每个方法第一个参数收 ``session``，仓库层不 open session、
不 commit。原因是这三条用例的事务形状互相矛盾：上传是「ingestion 自己一个事务写
files/chunks → 补 notebook_files 关系 → 顶笔记本时间」三段，删除是「删关系 →
引用计数 → 级联删」一段，重切是「先删页图行、再写新的」一段。仓库层替调用方开
事务，这三种粒度就都表达不出来。

级联的顺序也留在调用方（``file_store.delete_orphaned_file``）：那是引用计数策略
（ADR-001），不是存储细节。本模块只提供「删 chunks」「删页图」「删 files 行」这三个
动作，以及判「还有几个笔记本引用它」的那一次计数。

方言：类型强转（``f.id::text`` / ``CAST(... AS ...)``）、UUID 参数、``GREATEST``
与「每组只留一行」一律走 ``storage.dialect``（约定见该模块 docstring），本模块
不手写 ``::``，也不手写只有一种库认得的分组取行写法。窗口函数与 ``NULLS LAST``
两边都支持，不用分支。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Sequence

from sqlalchemy import text

from storage import dialect
from storage.queries import chunk_count_sql


class FileRepository:
    """files / notebook_files / chunks / page_images 的 SQL 仓库。

    方法名是领域操作（`find_by_content` / `attach` / `detach` / `delete_file`），不是
    「一条语句一个方法」的翻译层。写入的顺序与守卫留在调用方：去重要在落盘之前、
    引用归零才级联、页图行先删再写，这三条是那些用例的正确性依据。
    """

    async def set_exam_layout(self, session, file_id, layout) -> None:
        """写 `files.exam_layout`：这一列属于 files 表，写入口只能在这里。

        试卷切题（exam 模块）只决定值，落库仍由表的拥有方执行。
        """
        await session.execute(
            text("UPDATE files SET exam_layout = :layout WHERE id = :file_id"),
            {"layout": layout, "file_id": file_id},
        )

    # ------------------------------------------------------------------
    # 读
    # ------------------------------------------------------------------

    async def find_by_content(
        self, session, *, user_id: str, sha256: str, category: str
    ) -> dict | None:
        """内容寻址去重：同用户、同 sha256、同用途的那份文件（附切片数）。

        去重键是 `(user_id, sha256, category)`（唯一约束 `uq_files_user_sha_category`），
        判定只有这一处：命中就说明这份内容已经落过盘、解析过，调用方据此短路掉整条
        入库路径。`category` 参与键：同一份内容当课件与当试卷是两份数据（切法不同）。
        """
        row = (
            await session.execute(
                text(
                    f"SELECT f.id, {chunk_count_sql('f.id')} "
                    "FROM files f "
                    "WHERE f.user_id = :user_id AND f.sha256 = :sha256 "
                    "AND f.category = :category"
                ),
                {"user_id": user_id, "sha256": sha256, "category": category},
            )
        ).mappings().first()
        if row is None:
            return None
        return {"file_id": row["id"], "chunk_count": row["chunk_count"]}

    async def notebook_file(
        self, session, *, notebook_id: uuid.UUID, file_id: uuid.UUID
    ) -> dict | None:
        """这份文件**在这本笔记本里**的那一行 files（下载要的三列）；不在就 None。

        JOIN `notebook_files` 而不是先查 files 再查关系：归属与范围在同一条语句里，
        调用方漏一次校验就是跨笔记本读文件。
        """
        row = (
            await session.execute(
                text(
                    "SELECT f.original_filename, f.file_path, f.doc_type "
                    "FROM files f "
                    "JOIN notebook_files nf ON nf.file_id = f.id "
                    "WHERE nf.notebook_id = :notebook_id AND f.id = :file_id"
                ),
                {
                    "notebook_id": dialect.uuid_param(notebook_id),
                    "file_id": dialect.uuid_param(file_id),
                },
            )
        ).mappings().first()
        return dict(row) if row is not None else None

    async def page_scan_state(
        self, session, *, notebook_id: uuid.UUID, file_id: uuid.UUID
    ) -> dict | None:
        """这份文件在这本笔记本里抽过图没有；不在这个笔记本里就 None。

        返回行而不是标量，是因为「行不在」（→ 404）与「行在、`image_extraction_version`
        是 NULL」（S2 之前入库的老文件，没抽过图）是两件不同的事：后者前端什么都不
        显示，前者要 404。压成一个 `None` 就分不出来了。
        """
        row = (
            await session.execute(
                text(
                    "SELECT f.image_extraction_version "
                    "FROM files f "
                    "JOIN notebook_files nf ON nf.file_id = f.id "
                    "WHERE nf.notebook_id = :notebook_id AND f.id = :file_id"
                ),
                {
                    "notebook_id": dialect.uuid_param(notebook_id),
                    "file_id": dialect.uuid_param(file_id),
                },
            )
        ).mappings().first()
        return dict(row) if row is not None else None

    async def belongs_to_notebook(
        self, session, *, notebook_id: uuid.UUID, file_id: uuid.UUID
    ) -> bool:
        """这份文件在不在这本笔记本里（只要「在不在」，不要任何列）。"""
        row = (
            await session.execute(
                text(
                    "SELECT 1 "
                    "FROM files f "
                    "JOIN notebook_files nf ON nf.file_id = f.id "
                    "WHERE nf.notebook_id = :notebook_id AND f.id = :file_id"
                ),
                {
                    "notebook_id": dialect.uuid_param(notebook_id),
                    "file_id": dialect.uuid_param(file_id),
                },
            )
        ).first()
        return row is not None

    async def image_counts_by_page(self, session, file_id: uuid.UUID) -> list[dict]:
        """这份文件每页几张图（按页号升序）；没抽过图、这页没图都不出现在结果里。

        「没抽过图」不是 0 张图：前者由 `page_scan_state` 的
        `image_extraction_version IS NULL` 判，这里只负责「抽过的那些图」。
        """
        rows = (
            await session.execute(
                text(
                    "SELECT page_number, count(*) AS image_count "
                    "FROM page_images WHERE file_id = :file_id "
                    "GROUP BY page_number ORDER BY page_number"
                ),
                {"file_id": dialect.uuid_param(file_id)},
            )
        ).mappings().all()
        return [dict(row) for row in rows]

    async def reference_count(self, session, file_id: uuid.UUID) -> int:
        """这份文件还被几个笔记本引用（`notebook_files` 的行数）。

        调用方必须先删掉自己的那一条关系再问：「最后一个引用」按**当前库状态**判定，
        先问后删会把「自己这条」算进去，于是永远归不了零。
        """
        value = (
            await session.execute(
                text("SELECT COUNT(*) FROM notebook_files WHERE file_id = :file_id"),
                {"file_id": dialect.uuid_param(file_id)},
            )
        ).scalar_one()
        return int(value)

    async def all_file_ids(self, session) -> set:
        """库里全部 `files.id`（启动时孤儿清扫的「已知集合」）。

        一次全表取 id 而不是逐个路径去点查：清扫要对磁盘上每个文件问一次「库里有
        没有这一行」，N 个文件就是 N 次往返，而一条语句就够。
        """
        return set((await session.execute(text("SELECT id FROM files"))).scalars())

    async def quiz_source_file_ids(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        user_id: str,
        category: str,
        need_embedding: bool,
    ) -> list[str]:
        """这本笔记本里「能用来出题」的文件 id，按展示名升序。

        四个条件全在 SQL 里，缺一个都会让接口 200 之后在生成阶段炸：属于这本笔记本、
        资源已启用、笔记本与文件都归属 `user_id`、用途就是 `category`（试卷切成题之后
        只是参考题，不是出题来源）。归属比两次（`notebooks.user_id` 与 `files.user_id`）
        是有意的：文件行与笔记本关系行可以分别属于不同的人，只查一处等于漏了一条越权路。

        `need_embedding` 那一支**不能**留给调用方用 Python 判：要判就得把整批切片读
        回来，而「没有向量的课件出不了题」是同一件事的两种判法，两处各写一次迟早不
        一致。`CAST(:need_embedding AS boolean) = false` 让这一支在关掉时整条短路，不
        需要第二份 SQL。

        排序按 `COALESCE(display_name, original_filename)`：用户在笔记本里改过的名字优先，
        没有关系行的那种老数据退回原始文件名。顺序由 SQL 定，界面照抄。
        """
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT {dialect.cast("f.id", "text")} AS file_id
                    FROM notebook_files nf
                    JOIN files f ON f.id = nf.file_id
                    JOIN notebooks n ON n.id = nf.notebook_id AND n.user_id = :user_id
                    WHERE nf.notebook_id = :notebook_id
                      AND nf.is_enabled
                      AND f.user_id = :user_id
                      AND f.category = :category
                      AND (
                            {dialect.cast(":need_embedding", "bool")} = false
                         OR EXISTS (
                                SELECT 1 FROM chunks c
                                WHERE c.file_id = f.id AND c.embedding IS NOT NULL
                            )
                      )
                    ORDER BY COALESCE(nf.display_name, f.original_filename)
                    """
                ),
                {
                    "notebook_id": dialect.uuid_param(notebook_id),
                    "user_id": user_id,
                    "category": category,
                    "need_embedding": need_embedding,
                },
            )
        ).scalars().all()
        return [str(row) for row in rows]

    async def sampled_chunks(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        user_id: str,
        file_ids: Sequence[str],
        segments: int,
    ) -> list[dict]:
        """把每个文件按页码分层，每层取一段（一条 SQL 出全部文件的样本）。

        分层而不是 `ORDER BY chunk_index LIMIT N`：后者只会把开头几页取满，后面几章的
        知识点永远提炼不出来。PDF（有 `page_number`）在该文件 min..max 页上等分
        `segments` 段，每段取 `chunk_index` 最靠前的那一段；DOCX（`page_number IS
        NULL`）退回按 `chunk_index` 等距取。两种情形共用 `bucketed` 那一层，`segment`
        的算法是唯一分叉点。

        同一笔记本、同一用户、只取启用且**已向量化**的片段：与检索端口同一口径。没向量
        的块进来只会让选点与证据都指向一段查不到的材料。

        每个 `(file_id, segment)` 只留一行，`ORDER BY` 的其余几列决定留哪一行，所以它们
        是这条语句的一部分，不能省。取行写法两种库不同（PG 的 `DISTINCT ON` / SQLite 的
        窗口序号），那段由 `dialect.pick_one_per` 给，两个分支返回的列与顺序一致。
        `chunk_id` 写在排序键最后一位：并列时取哪一行本来没有定义，而同一个文件里一块
        切片只出现一次（`notebook_files` 对 `(notebook_id, file_id)` 唯一），补上它只让
        顺序确定，不改取到哪一行。
        """
        segments_cast = dialect.cast(":segments", "int")
        by_page = dialect.cast(
            f"(s.page_number - s.min_page) * {segments_cast}", "numeric"
        )
        by_index = dialect.cast(f"(s.rn - 1) * {segments_cast}", "numeric")
        page_span = dialect.greatest("s.max_page - s.min_page + 1", "1")
        chunk_span = dialect.greatest("s.total", "1")
        pick = dialect.pick_one_per(
            "bucketed",
            "chunk_id, file_id, doc_title, page_number, chunk_index, content",
            "file_id, segment",
            "page_number NULLS LAST, chunk_index, chunk_id",
        )
        rows = (
            (
                await session.execute(
                    text(
                        f"""
                        WITH mine AS (
                            SELECT c.id AS chunk_id,
                                   c.file_id,
                                   c.chunk_index,
                                   c.page_number,
                                   c.content,
                                   COALESCE(nf.display_name, f.original_filename) AS doc_title
                            FROM chunks c
                            JOIN files f ON f.id = c.file_id
                            JOIN notebook_files nf ON nf.file_id = c.file_id
                                 AND nf.notebook_id = :notebook_id
                            JOIN notebooks n ON n.id = nf.notebook_id AND n.user_id = :user_id
                            WHERE nf.notebook_id = :notebook_id
                              AND nf.is_enabled
                              AND f.user_id = :user_id
                              AND c.embedding IS NOT NULL
                              AND {dialect.any_list("c.file_id", ":file_ids", cast="uuid")}
                        ),
                        spread AS (
                            SELECT m.*,
                                   MIN(m.page_number) OVER (PARTITION BY m.file_id) AS min_page,
                                   MAX(m.page_number) OVER (PARTITION BY m.file_id) AS max_page,
                                   ROW_NUMBER() OVER (
                                       PARTITION BY m.file_id
                                       ORDER BY m.page_number NULLS LAST, m.chunk_index
                                   ) AS rn,
                                   COUNT(*) OVER (PARTITION BY m.file_id) AS total
                            FROM mine m
                        ),
                        bucketed AS (
                            SELECT s.*,
                                   CASE
                                     WHEN s.page_number IS NOT NULL THEN
                                       floor(
                                           {by_page}
                                           / {page_span}
                                       )
                                     ELSE
                                       floor(
                                           {by_index}
                                           / {chunk_span}
                                       )
                                   END AS segment
                            FROM spread s
                        )
                        {pick}
                        """
                    ),
                    {
                        "notebook_id": dialect.uuid_param(notebook_id),
                        "user_id": user_id,
                        "file_ids": dialect.any_param(list(file_ids)),
                        "segments": int(segments),
                    },
                )
            )
            .mappings()
            .all()
        )
        return [dict(row) for row in rows]

    # ------------------------------------------------------------------
    # 写（事务由调用方掌握）
    # ------------------------------------------------------------------

    async def attach(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        file_id: uuid.UUID,
        display_name: str,
        now: datetime,
    ) -> None:
        """把文件挂到笔记本上；已经挂过就只改「本笔记本里的显示名」。

        UPSERT 而不是「先查后插」：同一份内容重复上传时关系本来就在，一次并发里
        两个请求都查到「没有」再都去 INSERT，第二个会撞唯一约束——上传接口就以 500
        收场，而用户看到的应该是 deduped=true。`added_at` 在冲突分支里刻意不动：
        「什么时候加进这本笔记本的」不因为重传而变。

        主键在这里现生成：它是存储细节，与冲突时被丢弃的那份 id 一样没人该关心。

        `now` 原样落库（调用方给的是 naive UTC）：`added_at` 是 ``timestamp``，PG 上
        喂带时区的值反而要让驱动替它做一次解释，那会改动这一列现在的写法。
        """
        await session.execute(
            text(
                "INSERT INTO notebook_files "
                "(id, notebook_id, file_id, display_name, added_at) "
                "VALUES (:id, :notebook_id, :file_id, :display_name, :now) "
                "ON CONFLICT (notebook_id, file_id) "
                "DO UPDATE SET display_name = EXCLUDED.display_name"
            ),
            {
                "id": dialect.uuid_param(uuid.uuid4()),
                "notebook_id": dialect.uuid_param(notebook_id),
                "file_id": dialect.uuid_param(file_id),
                "display_name": display_name,
                "now": now,
            },
        )

    async def set_enabled(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        file_id: uuid.UUID,
        enabled: bool,
    ) -> int:
        """改「这份文件在本笔记本的检索参与度」，返回受影响行数（0 = 关系不存在）。"""
        result = await session.execute(
            text(
                "UPDATE notebook_files SET is_enabled = :enabled "
                "WHERE notebook_id = :notebook_id AND file_id = :file_id"
            ),
            {
                "enabled": enabled,
                "notebook_id": dialect.uuid_param(notebook_id),
                "file_id": dialect.uuid_param(file_id),
            },
        )
        return result.rowcount

    async def detach(
        self, session, *, notebook_id: uuid.UUID, file_id: uuid.UUID
    ) -> int:
        """删掉「这份文件在这本笔记本」的关系，返回受影响行数（0 = 本来就没有）。

        只删关系、不动 files/chunks：同一份内容可能还被别的笔记本引用着，
        「要不要连文件一起删」是调用方的引用计数判定（见 `reference_count`）。
        """
        result = await session.execute(
            text(
                "DELETE FROM notebook_files "
                "WHERE notebook_id = :notebook_id AND file_id = :file_id"
            ),
            {
                "notebook_id": dialect.uuid_param(notebook_id),
                "file_id": dialect.uuid_param(file_id),
            },
        )
        return result.rowcount

    async def delete_chunks(self, session, file_id: uuid.UUID) -> None:
        """删这份文件的全部切片。

        显式删而不是靠外键级联：不依赖数据库的 DDL 是否真带 `ON DELETE CASCADE`
        （历史库未必有）。
        """
        await session.execute(
            text("DELETE FROM chunks WHERE file_id = :file_id"),
            {"file_id": dialect.uuid_param(file_id)},
        )

    async def delete_page_images(self, session, file_id: uuid.UUID) -> None:
        """删这份文件的页图行。

        两处都显式删：一处是「引用归零」的级联（外键虽带 CASCADE，历史库的 DDL 未必
        有），另一处是重切之前的幂等清空——同一个 `file_id` 再走一遍 ingest 时，
        旧行不先删干净，张数就会翻倍（目录由写盘那一步清）。
        """
        await session.execute(
            text("DELETE FROM page_images WHERE file_id = :file_id"),
            {"file_id": dialect.uuid_param(file_id)},
        )

    async def delete_file(
        self, session, *, file_id: uuid.UUID, user_id: str
    ) -> tuple[bool, str | None]:
        """删这份文件的 files 行（只删属于 `user_id` 的那一行），返回 (删掉没有, 落盘路径)。

        `WHERE user_id = :user_id` 是归属守卫：删别人的文件不该因为「引用计数算错了」
        就真删掉。路径由 `RETURNING` 带回来——盘上的文件在事务提交后由调用方删
        （路径只有它知道根目录），所以这里必须把路径交给它。

        路径可能真的是 NULL（列可空）：那时返回 `(True, None)`，语义是「行删了、
        盘上没什么可删」。
        """
        row = (
            await session.execute(
                text(
                    "DELETE FROM files "
                    "WHERE id = :file_id AND user_id = :user_id "
                    "RETURNING file_path"
                ),
                {"file_id": dialect.uuid_param(file_id), "user_id": user_id},
            )
        ).first()
        if row is None:
            return False, None
        return True, row[0]
