"""存量试卷回填：把还没切过的卷切成题（S5 的一次性脚本）。

## 一句话

S5 把「出题时兜底切题」那条路删了（出题只剩课件一条路），所以切题只剩两个入口：

```
新卷：上传后台 file_service.upload → schedule_split        ← 一直在，不用动
存量：本脚本（一次性）                                      ← 之前靠出题兜底，那条路没了
```

**已知边界：本脚本只切题，不分类。** 分类（这卷的哪道题考哪个知识点）挂在「知识点
详情被打开」上懒触发（`GET …/files/{id}/knowledge-points`），因为分类需要知识点，
而知识点是首次出题才提炼的——上传时可能一个点都还没有。

## 幂等

`exam_layout` 非空的卷**直接跳过**：`ensure_split` 本身能续跑（已读完的页不再调
视觉），但它重跑一次会「删旧题 → 插新题」，而 `knowledge_point_evidence` 的题目证据
是 `ON DELETE CASCADE`——重切会把已经标好的分类映射一起删掉。所以「已经切过」不是
省钱，是不破坏已经标好的东西。

连跑两次：第二次 6 份全是 `already_split`，`exam_questions` 行数不变。

## 视觉没配时

`ensure_split` 在视觉不可用时什么都不写、返回 None（部署级状态，不是这份卷的属性）。
脚本不把它当失败，只在报告里写 `skipped_no_vision` 并提示配好视觉后再跑。

用法（在 backend/ 下）：

    .venv\\Scripts\\python.exe scripts/backfill_exam_bank.py
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import structlog
from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from services import exam_vision  # noqa: E402
from services.exam_split_service import ExamSplitService  # noqa: E402
from storage.database import get_session  # noqa: E402

logger = structlog.get_logger()

# 每份卷的预算：`ensure_split` 自己逐页收敛（每页 120s、整卷 300s），这里给足一份
# 整卷的上界就够——它只是上界，不是「每份都跑这么久」。
PER_FILE_BUDGET_S = 300.0

# 库里所有 exam 文件及其切题状态。按文件名排序，报告可对账。
# `:notebook_id` 为 NULL 时是「全库」；给了就只回填那一本（测试与单本重跑用）。
# 用 EXISTS 而不是 JOIN + DISTINCT：同一份卷可以挂进多本笔记本，DISTINCT 配上
# `ORDER BY f.original_filename, f.id` 会撞「ORDER BY 表达式必须出现在选择列表中」。
LIST_SQL = """
    SELECT f.id::text                     AS file_id,
           f.original_filename            AS filename,
           f.exam_layout                  AS layout,
           (SELECT count(*) FROM chunks c
             WHERE c.file_id = f.id AND c.page_number IS NOT NULL) AS pages,
           (SELECT count(*) FROM exam_questions q
             WHERE q.file_id = f.id)      AS questions
      FROM files f
     WHERE f.category = 'exam'
       AND EXISTS (
             SELECT 1 FROM notebook_files nf
              WHERE nf.file_id = f.id
                AND (CAST(:notebook_id AS uuid) IS NULL
                     OR nf.notebook_id = CAST(:notebook_id AS uuid))
           )
     ORDER BY f.original_filename, f.id
"""

# 单份卷的同一组数（切完之后重新读一次，报告里的数字才是库里的真值）
ONE_FILE_SQL = """
    SELECT f.exam_layout                                       AS layout,
           (SELECT count(*) FROM chunks c
             WHERE c.file_id = f.id AND c.page_number IS NOT NULL) AS pages,
           (SELECT count(*) FROM exam_questions q
             WHERE q.file_id = f.id)                           AS questions
      FROM files f
     WHERE f.id = :file_id
"""


@dataclass
class FileReport:
    file_id: str
    filename: str
    layout_before: str | None
    layout_after: str | None
    pages: int
    questions: int
    # already_split / split / skipped_no_vision / skipped_no_text
    status: str


@dataclass
class BackfillReport:
    question_rows_before: int
    question_rows_after: int
    split: int = 0
    files: list[FileReport] = field(default_factory=list)


async def _count_questions(session) -> int:
    return int((await session.execute(text("SELECT count(*) FROM exam_questions"))).scalar() or 0)


async def _list_files(session, notebook_id: str | None) -> list[dict]:
    return [
        dict(row)
        for row in (
            await session.execute(text(LIST_SQL), {"notebook_id": notebook_id})
        )
        .mappings()
        .all()
    ]


async def backfill(
    session_factory=get_session,
    *,
    notebook_id: str | None = None,
    deadline_at: float | None = None,
) -> BackfillReport:
    """逐份 `ensure_split` 还没切过的卷；返回逐份结果。可重复调用。

    Args:
        notebook_id: 只回填这一本笔记本里的卷；None = 全库（CLI 的默认）。测试用它
            把范围收在自己的造数上——不然会拿替身视觉去切真实的试卷文件。
    """
    service = ExamSplitService(session_factory=session_factory)
    vision_ready = exam_vision.configured()

    async with session_factory() as session:
        report = BackfillReport(
            question_rows_before=await _count_questions(session),
            question_rows_after=0,
        )
        files = await _list_files(session, notebook_id)

    for row in files:
        layout_before = row["layout"]
        if layout_before is not None:
            report.files.append(
                FileReport(
                    file_id=row["file_id"],
                    filename=row["filename"],
                    layout_before=layout_before,
                    layout_after=layout_before,
                    pages=int(row["pages"] or 0),
                    questions=int(row["questions"] or 0),
                    status="already_split",
                )
            )
            continue

        budget = (
            deadline_at
            if deadline_at is not None
            else time.monotonic() + PER_FILE_BUDGET_S
        )
        layout = await service.ensure_split(
            file_id=row["file_id"], deadline_at=budget
        )

        async with session_factory() as session:
            row_after = (
                await session.execute(
                    text(ONE_FILE_SQL), {"file_id": row["file_id"]}
                )
            ).mappings().first()
            report.question_rows_after = await _count_questions(session)

        report.files.append(
            FileReport(
                file_id=row["file_id"],
                filename=row["filename"],
                layout_before=None,
                layout_after=row_after["layout"] if row_after else layout,
                pages=int(row_after["pages"] or 0) if row_after else 0,
                questions=int(row_after["questions"] or 0) if row_after else 0,
                status=(
                    "split"
                    if layout is not None
                    else (
                        "skipped_no_vision" if not vision_ready else "skipped_no_text"
                    )
                ),
            )
        )
        if layout is not None:
            report.split += 1

    if report.question_rows_after == 0:
        async with session_factory() as session:
            report.question_rows_after = await _count_questions(session)

    logger.info(
        "exam_backfill_done",
        files=len(report.files),
        split=report.split,
        question_rows=report.question_rows_after,
    )
    return report


def main() -> None:
    report = asyncio.run(backfill())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    pending = [
        item for item in report.files if item.status == "skipped_no_vision"
    ]
    if pending:
        print(
            f"\n有 {len(pending)} 份卷没切：视觉模型没配（部署级状态，不是这些卷的"
            "问题）。配好视觉之后重跑本脚本即可，已切过的会跳过。"
        )
        return
    print(
        f"\n本次切了 {report.split} 份；exam_questions 行数 "
        f"{report.question_rows_before} → {report.question_rows_after}。"
        "分类不在这里做：打开任意一份资料的知识点清单时会懒触发。"
    )


if __name__ == "__main__":
    main()
