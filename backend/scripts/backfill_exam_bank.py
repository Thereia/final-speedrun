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

## `ensure_split` 返回 None 时（三种含义，别混成一种）

| 含义 | 报告里的 `status` | 处置 |
|---|---|---|
| 视觉没配 | `skipped_no_vision` | 部署级状态，配好视觉再跑 |
| **某页失败但还能重试**（`retry_count` 未达上限，或预算用完） | **`incomplete`** | 再跑一次本脚本，已读完的页不会重切 |
| 文件缺失 / 读不了 / 切题抛异常 | **`incomplete`** | 查日志里的 `exam_split_no_file` / `exam_split_failed` |

后两种都**什么都没写**（`exam_layout` 仍是 NULL），所以要跑第二次；
早期版本把这两类一律写成 `skipped_no_text`，等于报告说「这份卷没有文字层」——
而实际原因可能是「第 2 页 429 了」，看报告的人会被误导成这份卷永远切不出来。

用法（在 backend/ 下）：

    .venv\\Scripts\\python.exe scripts/backfill_exam_bank.py
"""

from __future__ import annotations

import argparse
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
    # already_split / split / skipped_no_vision / incomplete
    # incomplete = 视觉可用但还没到终态（某页可重试失败 / 预算用完 / 文件读不了）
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
                        "skipped_no_vision" if not vision_ready else "incomplete"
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


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    """解析命令行。

    没有它的时候 `--help` 不会打用法，而是**直接对全库开始回填**——命令看起来只查了
    帮助，实际在写库。
    """
    parser = argparse.ArgumentParser(
        prog="backfill_exam_bank",
        description="把还没切过的存量试卷切成题（S5 的一次性脚本，可重复执行）。",
    )
    parser.add_argument(
        "--notebook-id",
        default=None,
        help="只回填这一本笔记本里的卷；省略 = 全库。",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = _parse_args(argv)
    report = asyncio.run(backfill(notebook_id=args.notebook_id))
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))

    no_vision = [item for item in report.files if item.status == "skipped_no_vision"]
    incomplete = [item for item in report.files if item.status == "incomplete"]

    if no_vision:
        print(
            f"\n有 {len(no_vision)} 份卷没切：视觉模型没配（部署级状态，不是这些卷的"
            "问题）。配好视觉之后重跑本脚本即可，已切过的会跳过。"
        )
    if incomplete:
        names = "、".join(item.filename for item in incomplete)
        print(
            f"\n有 {len(incomplete)} 份卷还没到终态，什么都没写：{names}"
            "\n常见原因是某页第一次失败（还能重试）或整卷预算用完——"
            "直接再跑一次本脚本，已读完的页不会重切。"
            "若是文件缺失，日志里会有 exam_split_no_file / exam_split_failed。"
        )
    if no_vision or incomplete:
        return
    print(
        f"\n本次切了 {report.split} 份；exam_questions 行数 "
        f"{report.question_rows_before} → {report.question_rows_after}。"
        "分类不在这里做：打开任意一份资料的知识点清单时会懒触发。"
    )


if __name__ == "__main__":
    main()
