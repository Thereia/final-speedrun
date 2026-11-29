"""真卷切题 eval（一次性脚本，**不进 CI**）。

CI 里切题一律打桩（`tests/exam_test_support`），因为真调用 30s+/页、非确定、要外网。
质量验证只能跑一次、把数字贴进 `docs/`：这就是那个脚本。

## 它做什么

1. 从库里挑几份 `category='exam'` 的 PDF（按原文件名排序，取 `--limit` 份）
2. 为一个**临时用户**建临时的 files 行指向同一批 PDF 的路径（**只读原件**）：
   不碰真实笔记本的数据、不动它们的 `exam_layout` / 题库
3. 逐份真跑 `ExamSplitService.ensure_split`（真视觉模型，参数就是 P2 落地的
   100dpi / 8000 token / 120s 每页）
4. 打印每页状态、题数、每题题干前 40 字，并把结果写成 markdown
5. 收尾：删掉临时用户的全部数据

## 用法

```bash
cd backend
# 智谱官方端点（默认，配 .env 里的 ZHIPU_API_KEY）
.venv/Scripts/python.exe scripts/eval_exam_split.py --limit 2 \
    --model glm-4v-flash --out ../docs/archive/p2-exam-split-eval.md

# 其它 OpenAI 兼容端点
.venv/Scripts/python.exe scripts/eval_exam_split.py --limit 1 \
    --model deepseek-flash --base-url https://tokenflux.example/v1 --api-key "$KEY"
```

`CHAT_VISION_MODEL` 只从命令行来：脚本自己不读 `.env` 里那个值，免得「跑了一遍
eval」顺手把部署配置改掉。
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

ZHIPU_BASE_URL = "https://open.bigmodel.cn/api/paas/v4"

# 每题题干打印多少字：够看出「读对了没有」，又不刷屏
STEM_PREVIEW = 40


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="真卷切题 eval（一次性脚本）")
    parser.add_argument("--limit", type=int, default=2, help="跑几份卷（默认 2）")
    parser.add_argument("--model", default="glm-4v-flash", help="视觉模型名")
    parser.add_argument(
        "--base-url",
        default=ZHIPU_BASE_URL,
        help="视觉端点（默认智谱 OpenAI 兼容端点）",
    )
    parser.add_argument(
        "--api-key",
        default="",
        help="视觉端点密钥；留空用 ZHIPU_API_KEY",
    )
    parser.add_argument(
        "--out",
        default=str(BACKEND_ROOT.parent / "docs" / "p2-exam-split-eval.md"),
        help="结果写到哪（markdown）",
    )
    parser.add_argument(
        "--uploads",
        default=str(BACKEND_ROOT / "uploads" / "files"),
        help=(
            "落盘目录：库里 file_path 是相对路径（相对上传那个进程的 cwd），"
            "按文件名到这里找原件"
        ),
    )
    parser.add_argument(
        "--only",
        default="",
        help="只跑文件名里含这个子串的卷（连着跑两次就能看到「续跑」）",
    )
    return parser.parse_args()


def _resolve_pdf(file_path: str, uploads: Path) -> Path | None:
    """库里的 file_path → 盘上真实的 PDF。

    两个现实：老行的 `file_path` 是**相对路径**（上传那个进程的 cwd 拼出来的），
    而跑 eval 的进程 cwd 可能不是它。所以先试相对/绝对原样，再按文件名到
    `--uploads` 里找。只认 `.pdf`：库里还混着测试造的行（指向 fixture PNG），
    那不是试卷。
    """
    candidates = [Path(file_path)]
    if not Path(file_path).is_absolute():
        candidates.append(BACKEND_ROOT / file_path)
        candidates.append(uploads / Path(file_path).name)
    for candidate in candidates:
        if candidate.suffix.lower() == ".pdf" and candidate.is_file():
            return candidate
    return None


async def _pick_exam_pdfs(limit: int, uploads: Path, only: str = "") -> list[dict]:
    """库里现有 exam PDF（原文件名 + 磁盘路径），按文件名排序取前几份。"""
    from sqlalchemy import text

    from storage.database import get_session

    async with get_session() as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT DISTINCT ON (original_filename)
                           original_filename, file_path
                      FROM files
                     WHERE category = 'exam' AND doc_type = 'pdf'
                     ORDER BY original_filename, created_at
                    """
                )
            )
        ).mappings().all()

    picked: list[dict] = []
    for row in rows:
        resolved = _resolve_pdf(row["file_path"] or "", uploads)
        if resolved is None:
            continue
        picked.append(
            {"original_filename": row["original_filename"], "path": resolved}
        )
    picked.sort(key=lambda row: row["original_filename"])
    if only:
        picked = [row for row in picked if only in row["original_filename"]]
    if not picked:
        raise SystemExit("库里没有可用的 exam PDF（或落盘路径都失效了）")
    return picked[:limit]


async def _run(pdfs: list[dict], args: argparse.Namespace) -> list[dict]:
    """为每份 PDF 造一条临时 files 行并真跑一次切题。"""
    from sqlalchemy import text

    from services.exam_split_service import ExamSplitService
    from storage.database import get_session

    user_id = f"eval_p2_{uuid.uuid4().hex[:8]}"
    notebook_id = uuid.uuid4()
    results: list[dict] = []

    async with get_session() as session:
        await session.execute(
            text(
                "INSERT INTO notebooks (id, user_id, title, created_at, updated_at) "
                "VALUES (:id, :user_id, 'P2 eval', now() AT TIME ZONE 'UTC', "
                "        now() AT TIME ZONE 'UTC')"
            ),
            {"id": notebook_id, "user_id": user_id},
        )
        await session.commit()

    splitter = ExamSplitService()
    try:
        for pdf in pdfs:
            file_id = uuid.uuid4()
            async with get_session() as session:
                await session.execute(
                    text(
                        """
                        INSERT INTO files
                            (id, user_id, sha256, original_filename, doc_type,
                             category, file_path, size, created_at)
                        VALUES (:id, :user_id, :sha256, :filename, 'pdf', 'exam',
                                :file_path, :size, now() AT TIME ZONE 'UTC')
                        """
                    ),
                    {
                        "id": file_id,
                        "user_id": user_id,
                        "sha256": uuid.uuid4().hex * 2,
                        "filename": pdf["original_filename"],
                        "file_path": str(pdf["path"]),
                        "size": pdf["path"].stat().st_size,
                    },
                )
                await session.commit()

            started = time.monotonic()
            layout = await splitter.ensure_split(
                file_id=str(file_id),
                deadline_at=time.monotonic() + 900,  # eval 不受出题那 300s 约束
            )
            elapsed = time.monotonic() - started

            async with get_session() as session:
                pages = (
                    await session.execute(
                        text(
                            "SELECT page_number, status, page_role, questions "
                            "FROM exam_page_extractions WHERE file_id = :f "
                            "ORDER BY page_number"
                        ),
                        {"f": file_id},
                    )
                ).mappings().all()
                questions = (
                    await session.execute(
                        text(
                            "SELECT number, sub_number, stem, answer, "
                            "page_from, page_to FROM exam_questions "
                            "WHERE file_id = :f ORDER BY number, sub_number"
                        ),
                        {"f": file_id},
                    )
                ).mappings().all()

            results.append(
                {
                    "filename": pdf["original_filename"],
                    "layout": layout,
                    "elapsed_s": round(elapsed, 1),
                    "pages": [
                        {
                            "page_number": row["page_number"],
                            "status": row["status"],
                            "page_role": row["page_role"],
                            "questions": len(row["questions"] or []),
                        }
                        for row in pages
                    ],
                    "questions": [
                        {
                            "number": row["number"],
                            "sub_number": row["sub_number"],
                            "stem": (row["stem"] or "")[:STEM_PREVIEW],
                            "has_answer": bool(row["answer"]),
                            "page_from": row["page_from"],
                            "page_to": row["page_to"],
                        }
                        for row in questions
                    ],
                }
            )
            print(
                f"[eval] {pdf['original_filename']}: layout={layout} "
                f"{elapsed:.1f}s pages={len(pages)} questions={len(questions)}"
            )
    finally:
        # 收尾：临时用户的数据全部删掉（files / notebooks 级联带走题目与逐页状态）
        async with get_session() as session:
            await session.execute(
                text("DELETE FROM files WHERE user_id = :user_id"),
                {"user_id": user_id},
            )
            await session.execute(
                text("DELETE FROM notebooks WHERE user_id = :user_id"),
                {"user_id": user_id},
            )
            await session.commit()

    return results


def _render_markdown(results: list[dict], args: argparse.Namespace) -> str:
    stamp = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
    lines = [
        "# P2 真卷切题 eval（真模型，一次性）",
        "",
        f"> 跑于 {stamp}；模型 `{args.model}`；端点 `{args.base_url}`。",
        "> 这份结果由 `backend/scripts/eval_exam_split.py` 生成，**不进 CI**："
        "真调用 30s+/页、非确定、要外网。",
        "",
        "参数就是 P2 落地的参数：100dpi 渲图 / 每页 `max_tokens=8000` / 每页预算 120s / "
        "并发 3。",
        "",
        "| 文件 | 布局 | 页 | 题 | 耗时 |",
        "|---|---|---|---|---|",
    ]
    for result in results:
        lines.append(
            f"| {result['filename']} | `{result['layout']}` | {len(result['pages'])} "
            f"| {len(result['questions'])} | {result['elapsed_s']}s |"
        )

    for result in results:
        lines += [
            "",
            f"## {result['filename']}",
            "",
            "逐页状态：",
            "",
            "| 页 | status | page_role | 题数 |",
            "|---|---|---|---|",
        ]
        for page in result["pages"]:
            lines.append(
                f"| {page['page_number']} | `{page['status']}` | "
                f"{page['page_role'] or '-'} | {page['questions']} |"
            )
        lines += ["", "题（题干前 40 字）：", ""]
        if not result["questions"]:
            lines.append("（这一份没切出题）")
            continue
        lines += ["| 题号 | 题干 | 有答案 | 页码 |", "|---|---|---|---|"]
        for question in result["questions"]:
            stem = question["stem"].replace("|", "\\|")
            pages = (
                str(question["page_from"])
                if question["page_from"] == question["page_to"]
                else f"{question['page_from']}–{question['page_to']}"
            )
            label = (
                f"{question['number']}({question['sub_number']})"
                if question["sub_number"]
                else str(question["number"])
            )
            lines.append(
                f"| {label} | {stem} | {'是' if question['has_answer'] else '否'} "
                f"| {pages} |"
            )
    return "\n".join(lines) + "\n"


def main() -> None:
    args = _parse_args()

    # 环境变量必须在**任何** `get_settings()` 之前设好：Settings 只实例化一次
    # （lru_cache），设晚了这次运行用的还是 `.env` 里那套配置
    os.environ["CHAT_VISION_MODEL"] = args.model
    os.environ["CHAT_BASE_URL"] = args.base_url
    if args.api_key:
        os.environ["CHAT_API_KEY"] = args.api_key

    asyncio.run(_main(args))


async def _main(args: argparse.Namespace) -> None:
    """整段跑在**同一个**事件循环里。

    为什么要写成 async：`storage.database` 的引擎绑在创建它的 loop 上，两次
    `asyncio.run` 会让第二次拿到「Event loop is closed」。
    """
    pdfs = await _pick_exam_pdfs(args.limit, Path(args.uploads), args.only)
    results = await _run(pdfs, args)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(_render_markdown(results, args), encoding="utf-8")
    print(f"\n结果写入 {out_path}")


if __name__ == "__main__":
    main()
