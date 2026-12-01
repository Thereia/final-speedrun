"""试卷题库与参考题的 SQL 唯一出处。

    exam_page_extractions            逐页视觉结果（一条卷的一页一行，UNIQUE (file_id, page_number)）
    exam_questions                   切出来的题（UNIQUE (file_id, number, sub_number)）
    exam_classifications             这份卷在这本笔记本里的分类令牌（UNIQUE (notebook_id, file_id)）
    files.exam_layout                布局三态：NULL / by_question / by_page

原来这些语句散在三个 service 里（``exam_split_service`` / ``exam_classify_service``
/ ``exam_reference_service``）；搬到这里之后，service 只做预算、逐页编排、状态机
判定、日志与对外形状，不再拼 SQL。

事务边界仍由调用方掌握：每个方法第一个参数收 ``session``，仓库层不 open session、
不 commit。理由是这份卷的写有两种**互相矛盾的粒度**：逐页落库必须「一页一个事务」
（被杀时已完成的页不能丢），而合并那一步的「删旧题 → 插新题 → 删令牌 → 写布局」
必须四个一起成立。仓库层替调用方开事务，这两种粒度就都表达不出来。

方言：数组参数与类型强转走 ``storage.dialect``（约定见该模块 docstring），本模块不
手写 ``ANY(CAST(...))`` 与 ``::``。剩下的 PG 专有构造只有 advisory lock：它的语句本来
就住在 ``knowledge_point_repository.ADVISORY_LOCK_SQL``（一本笔记本一把锁、文件一把锁，
同一个语句），这里 import 那一个常量而不是抄第二份。SQLite 侧没有对应物，切题与分类
这两条链本来也跑不了，加一层空转的片段只会让「它到底等不等价」更难判断（同
``storage/quiz_set_repository.py`` 的口径）。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Sequence

from sqlalchemy import text

from storage import dialect
from storage.knowledge_point_repository import ADVISORY_LOCK_SQL


class ExamRepository:
    """试卷题库（逐页结果 / 题 / 分类令牌）与参考题的 SQL 仓库。

    方法名是领域操作（`replace_questions` / `save_page_extraction` /
    `add_question_links`），不是「一条语句一个方法」的翻译层。**顺序**留在 service 里：
    「先删题再插题」「先删令牌再写布局」「先删旧映射再插新映射」这几条是那些事务的
    正确性依据，读者该在 service 里一眼看全，而不是藏进仓库的一个大方法里。
    """

    # ------------------------------------------------------------------
    # 文件与布局
    # ------------------------------------------------------------------

    async def file(self, session, file_id: uuid.UUID) -> dict | None:
        """这一行 files（切题要 `file_path` 与 `doc_type`）；不在库里返回 None。"""
        row = (
            await session.execute(
                text(
                    "SELECT id, file_path, doc_type, exam_layout FROM files "
                    "WHERE id = :file_id"
                ),
                {"file_id": file_id},
            )
        ).mappings().first()
        return dict(row) if row else None

    async def layouts(
        self, session, file_ids: Sequence[uuid.UUID]
    ) -> dict[str, str | None]:
        """这批文件当前的布局；不在库里的文件不出现在结果里（调用方按 `by_page` 处理）。"""
        rows = (
            await session.execute(
                text(
                    "SELECT id, exam_layout FROM files "
                    f"WHERE {dialect.any_list('id', ':ids')}"
                ),
                {"ids": dialect.any_param(file_ids)},
            )
        ).all()
        return {str(row[0]): row[1] for row in rows}

    async def set_layout(self, session, file_id: uuid.UUID, layout: str) -> None:
        """写 `files.exam_layout`。"""
        await session.execute(
            text("UPDATE files SET exam_layout = :layout WHERE id = :file_id"),
            {"layout": layout, "file_id": file_id},
        )

    # ------------------------------------------------------------------
    # 逐页结果（exam_page_extractions）
    # ------------------------------------------------------------------

    async def page_extractions(self, session, file_id: uuid.UUID) -> list[dict]:
        """这份卷已落库的逐页结果，按页号升序（合并按页序拼答案，顺序是输入的一部分）。"""
        rows = (
            await session.execute(
                text(
                    """
                    SELECT page_number, status, page_role, retry_count, questions
                      FROM exam_page_extractions
                     WHERE file_id = :file_id
                     ORDER BY page_number
                    """
                ),
                {"file_id": file_id},
            )
        ).mappings().all()
        return [dict(row) for row in rows]

    async def save_page_extraction(
        self,
        session,
        *,
        file_id: uuid.UUID,
        page_number: int,
        status: str,
        page_role: str | None,
        questions: list | None,
        retry_count: int,
        extracted_at: datetime,
        error_message: str | None,
    ) -> None:
        """写一页结果，撞 `(file_id, page_number)` 就整行覆盖。

        UPSERT 而不是「有则 UPDATE、无则 INSERT」：续跑会重写已经试过的那一页，一条语句
        落定，不给两个执行者留下「都查到没有、都去 INSERT」的窗口。
        """
        await session.execute(
            text(
                f"""
                INSERT INTO exam_page_extractions
                    (file_id, page_number, status, page_role, questions,
                     retry_count, extracted_at, error_message)
                VALUES (:file_id, :page_number, :status, :page_role,
                        {dialect.cast(':questions', 'json')}, :retry_count, :extracted_at,
                        :error_message)
                ON CONFLICT (file_id, page_number) DO UPDATE SET
                    status = EXCLUDED.status,
                    page_role = EXCLUDED.page_role,
                    questions = EXCLUDED.questions,
                    retry_count = EXCLUDED.retry_count,
                    extracted_at = EXCLUDED.extracted_at,
                    error_message = EXCLUDED.error_message
                """
            ),
            {
                "file_id": file_id,
                "page_number": int(page_number),
                "status": status,
                "page_role": page_role,
                "questions": (
                    None
                    if questions is None
                    else json.dumps(questions, ensure_ascii=False)
                ),
                "retry_count": int(retry_count),
                "extracted_at": extracted_at,
                "error_message": error_message,
            },
        )

    # ------------------------------------------------------------------
    # 题（exam_questions）
    # ------------------------------------------------------------------

    async def replace_questions(
        self, session, file_id: uuid.UUID, rows: list[dict]
    ) -> None:
        """删这卷旧题再插新题。重切幂等靠的就是这一删。

        `rows` 是合并后的题（`number` / `label` / `sub_number` / `stem` / `answer` /
        `page_from` / `page_to`），主键与 `created_at` 在这里现生成：它们是存储细节，
        上面的合并纯函数不该知道。
        """
        await session.execute(
            text("DELETE FROM exam_questions WHERE file_id = :file_id"),
            {"file_id": file_id},
        )
        if not rows:
            return
        now = datetime.now(timezone.utc)
        await session.execute(
            text(
                """
                INSERT INTO exam_questions
                    (id, file_id, number, label, sub_number, stem, answer,
                     page_from, page_to, created_at)
                VALUES (:id, :file_id, :number, :label, :sub_number, :stem, :answer,
                        :page_from, :page_to, :created_at)
                """
            ),
            [
                {
                    "id": uuid.uuid4(),
                    "file_id": file_id,
                    "number": row["number"],
                    "label": row["label"],
                    "sub_number": row["sub_number"],
                    "stem": row["stem"],
                    "answer": row["answer"],
                    "page_from": row["page_from"],
                    "page_to": row["page_to"],
                    "created_at": now,
                }
                for row in rows
            ],
        )

    async def questions(self, session, file_id: uuid.UUID) -> list[dict]:
        """这卷的题（按 `(number, sub_number)`），分类的输入。"""
        rows = (
            await session.execute(
                text(
                    """
                    SELECT id, number, sub_number, stem, page_from
                      FROM exam_questions WHERE file_id = :file_id
                     ORDER BY number, sub_number
                    """
                ),
                {"file_id": file_id},
            )
        ).mappings().all()
        return [dict(row) for row in rows]

    async def question_stats(self, session, file_id: uuid.UUID) -> tuple[int, object]:
        """题集的 `(count, max(created_at))`：`questions_fingerprint` 的两个输入。

        重切常常不改变 count，变的是新行的 `created_at`，所以两个都要。
        """
        row = (
            await session.execute(
                text(
                    "SELECT count(*) AS count, max(created_at) AS latest "
                    "FROM exam_questions WHERE file_id = :file_id"
                ),
                {"file_id": file_id},
            )
        ).mappings().first()
        if row is None:
            return 0, None
        return int(row["count"] or 0), row["latest"]

    # ------------------------------------------------------------------
    # 分类令牌（exam_classifications）与题目-知识点映射
    # ------------------------------------------------------------------

    async def lock(self, session, key: object) -> None:
        """在当前事务里按 `key` 抢一把 advisory lock（提交/回滚时自动释放）。

        切题按文件抢（`key` = file_id）：两条路重切同一份卷时「删 + 插」不交错。
        分类按笔记本抢（`key` = notebook_id）：与课件提炼的 GC 用同一把锁。
        """
        await session.execute(text(ADVISORY_LOCK_SQL), {"key": str(key)})

    async def forget_classifications(self, session, file_id: uuid.UUID) -> None:
        """删这份卷的分类令牌（按文件，跨笔记本全删）。

        重切必须先删：删旧题会级联删掉映射行，而令牌的指纹只看点集与题集，不删的话
        新题永远不标，题目路径静默退化成页路径。
        """
        await session.execute(
            text("DELETE FROM exam_classifications WHERE file_id = :file_id"),
            {"file_id": file_id},
        )

    async def forget_question_links(
        self, session, *, notebook_id: uuid.UUID, file_id: uuid.UUID
    ) -> None:
        """删掉「这卷的题 × 这本笔记本的点」已有的映射（别的笔记本、别的文件都不动）。

        不能省：`ON CONFLICT DO NOTHING` 只增不减，第二次分类给出一组不同的点时会**并集**
        到第一次上，一道题就挂了两份点。
        """
        await session.execute(
            text(
                """
                DELETE FROM knowledge_point_evidence
                 WHERE exam_question_id IN (
                           SELECT id FROM exam_questions WHERE file_id = :file_id
                       )
                   AND point_id IN (
                           SELECT id FROM notebook_knowledge_points
                            WHERE notebook_id = :notebook_id
                       )
                """
            ),
            {"file_id": file_id, "notebook_id": notebook_id},
        )

    async def add_question_links(
        self,
        session,
        *,
        links: Sequence[tuple[uuid.UUID, uuid.UUID]],
        created_at: datetime,
    ) -> None:
        """写「这些题考这个点」的映射行；已经存在的（点, 题）静默跳过。

        `links` 是 `(point_id, exam_question_id)`。逐行一条 INSERT，与搬家前同形：
        `ON CONFLICT DO NOTHING` 只挡「(点, 题) 已存在」，别的约束（外键 / NOT NULL）撞了
        就该当场炸，批量发送会把「是哪一行」这条线索糊成整批的结果。
        """
        for point_id, question_id in links:
            await session.execute(
                text(
                    """
                    INSERT INTO knowledge_point_evidence
                        (id, point_id, chunk_id, exam_question_id, created_at)
                    VALUES (:id, :point_id, NULL, :question_id, :created_at)
                    ON CONFLICT (point_id, exam_question_id) DO NOTHING
                    """
                ),
                {
                    "id": uuid.uuid4(),
                    "point_id": point_id,
                    "question_id": question_id,
                    "created_at": created_at,
                },
            )

    async def save_classification(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        file_id: uuid.UUID,
        points_fingerprint: str,
        questions_fingerprint: str,
        classified_at: datetime,
        classified_count: int,
        unclassified_count: int,
    ) -> None:
        """写这份卷在这本笔记本里的分类令牌（撞 `(notebook_id, file_id)` 就整行覆盖）。"""
        await session.execute(
            text(
                """
                INSERT INTO exam_classifications
                    (notebook_id, file_id, points_fingerprint,
                     questions_fingerprint, classified_at, classified_count,
                     unclassified_count)
                VALUES (:notebook_id, :file_id, :points_fingerprint,
                        :questions_fingerprint, :classified_at,
                        :classified_count, :unclassified_count)
                ON CONFLICT (notebook_id, file_id) DO UPDATE SET
                    points_fingerprint = EXCLUDED.points_fingerprint,
                    questions_fingerprint = EXCLUDED.questions_fingerprint,
                    classified_at = EXCLUDED.classified_at,
                    classified_count = EXCLUDED.classified_count,
                    unclassified_count = EXCLUDED.unclassified_count
                """
            ),
            {
                "notebook_id": notebook_id,
                "file_id": file_id,
                "points_fingerprint": points_fingerprint,
                "questions_fingerprint": questions_fingerprint,
                "classified_at": classified_at,
                "classified_count": int(classified_count),
                "unclassified_count": int(unclassified_count),
            },
        )

    async def classification_states(
        self, session, *, notebook_id: uuid.UUID, file_ids: Sequence[str]
    ) -> list[dict]:
        """这批卷在这本笔记本里的令牌（没有令牌的行 `*_fingerprint` 为 NULL）。

        LEFT JOIN 而不是 INNER：没有令牌正是「还没标过」，那条行必须留在结果里。
        """
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT {dialect.cast('f.id', 'text')} AS file_id,
                           f.exam_layout AS exam_layout,
                           c.points_fingerprint AS points_fingerprint,
                           c.questions_fingerprint AS questions_fingerprint
                      FROM files f
                      LEFT JOIN exam_classifications c
                        ON c.file_id = f.id AND c.notebook_id = :notebook_id
                     WHERE {dialect.any_list('f.id', ':file_ids', cast='uuid')}
                    """
                ),
                {
                    "notebook_id": notebook_id,
                    "file_ids": dialect.any_param(file_ids),
                },
            )
        ).mappings().all()
        return [dict(row) for row in rows]

    # ------------------------------------------------------------------
    # 这本笔记本有什么可对齐的东西
    # ------------------------------------------------------------------

    async def points(self, session, notebook_id: uuid.UUID) -> list[dict]:
        """这本笔记本的知识点（`{id, name}`，按文档序）。

        闭集分类的候选集：一道题只能从这些点里挑。顺序只影响服务端现编的整数编号，
        但每次重标必须给出同一套编号，所以 `ORDER BY` 是必要的。
        """
        rows = (
            await session.execute(
                text(
                    """
                    SELECT id, name FROM notebook_knowledge_points
                     WHERE notebook_id = :notebook_id
                     ORDER BY created_at, id
                    """
                ),
                {"notebook_id": notebook_id},
            )
        ).mappings().all()
        return [dict(row) for row in rows]

    async def has_points(self, session, notebook_id: uuid.UUID) -> bool:
        """这本笔记本提炼过知识点没有。没有就不必分类：没有任何东西可对齐。

        读的是 `notebook_knowledge_points`（知识点的表），这段 SQL 仍归这里：它是分类的
        前置判据——「要不要分类」留在分类服务，「怎么问库」留在仓库。
        """
        return bool(
            (
                await session.execute(
                    text(
                        "SELECT 1 FROM notebook_knowledge_points"
                        " WHERE notebook_id = :notebook_id LIMIT 1"
                    ),
                    {"notebook_id": notebook_id},
                )
            ).first()
        )

    async def exam_files(self, session, notebook_id: uuid.UUID) -> list[str]:
        """这本笔记本里**切得出题**的试卷 id（`exam_layout='by_question'`）。

        只认 `by_question`：按页切的卷没有 `exam_questions` 行，没有任何东西可以对齐。
        """
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT {dialect.cast('f.id', 'text')} AS file_id
                      FROM files f
                      JOIN notebook_files nf ON nf.file_id = f.id
                     WHERE nf.notebook_id = :notebook_id
                       AND f.category = 'exam'
                       AND f.exam_layout = 'by_question'
                     ORDER BY f.original_filename, f.id
                    """
                ),
                {"notebook_id": notebook_id},
            )
        ).scalars().all()
        return [row for row in rows if row]

    # ------------------------------------------------------------------
    # 参考题
    # ------------------------------------------------------------------

    async def reference_questions(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        point_ids: Sequence[str],
        limit: int,
    ) -> list[dict]:
        """这些知识点**以前考过**的真题原文（每个点最多 `limit` 道），未分组。

        `ROW_NUMBER() OVER (PARTITION BY point_id ...)` + `rn <= :limit`：一个点的上限
        在库里裁，不是把该卷所有题都捞回 Python 再切。N 个点仍然只有一条查询。

        `notebook_id` 只用来取「这份卷在本笔记本里叫什么」（`notebook_files.display_name`
        优先，没有才用原始文件名）：同一份文件在两本笔记本里可以是两个名字。
        """
        rows = (
            await session.execute(
                text(
                    f"""
                    WITH ranked AS (
                        SELECT e.point_id                  AS point_id,
                               q.number                    AS number,
                               q.sub_number                AS sub_number,
                               q.page_from                 AS page_from,
                               COALESCE(nf.display_name, f.original_filename) AS file_name,
                               ROW_NUMBER() OVER (
                                   PARTITION BY e.point_id
                                   ORDER BY q.number, q.sub_number
                               )                           AS rn
                          FROM knowledge_point_evidence e
                          JOIN exam_questions q ON q.id = e.exam_question_id
                          JOIN files f ON f.id = q.file_id
                          LEFT JOIN notebook_files nf
                            ON nf.file_id = q.file_id
                           AND nf.notebook_id = :notebook_id
                         WHERE {dialect.any_list('e.point_id', ':point_ids', cast='uuid')}
                           AND e.exam_question_id IS NOT NULL
                    )
                    SELECT {dialect.cast('point_id', 'text')} AS point_id,
                           number,
                           sub_number,
                           page_from,
                           file_name
                      FROM ranked
                     WHERE rn <= :limit
                     ORDER BY point_id, number, sub_number
                    """
                ),
                {
                    "notebook_id": notebook_id,
                    "point_ids": dialect.any_param(point_ids),
                    "limit": int(limit),
                },
            )
        ).mappings().all()
        return [dict(row) for row in rows]
