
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

from modules.exam import vision as exam_vision
from modules.exam.split import ExamSplitService
from storage.database import get_session  # noqa: E402

logger = structlog.get_logger()

PER_FILE_BUDGET_S = 300.0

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
