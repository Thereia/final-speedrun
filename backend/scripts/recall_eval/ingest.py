"""RECALL EVAL 步骤 1：把去重后的课件灌进独立评测库，并提炼知识点当检索标签。

用法（cwd 必须是 backend）：

    .venv/Scripts/python.exe scripts/recall_eval/ingest.py            # 全量
    .venv/Scripts/python.exe scripts/recall_eval/ingest.py --reset    # 重建评测库
    .venv/Scripts/python.exe scripts/recall_eval/ingest.py --skip-points

设计取舍，三条：

1. **去重按文件字节 sha256**，与产品自己的去重键 `(user_id, sha256, category)` 同口径。
   实测本机 30 个 PDF 里有两组副本（一组 8 份、一组 4 份），按字节和按提取文本
   去重都得到 20 份且分组完全一致。不去重的话同一段内容在多个 file_id 下各有一份，
   检索命中的那个副本不一定是标签指定的那个 chunk_id —— 指标会被系统性压低，
   而且压低多少取决于副本数，不可解释。

2. **知识点由产品自己的提炼链路产出**（`FilePointsService.ensure_file_points`）。
   它读的是这份文件的全部 chunk、不走向量检索，所以拿它的证据当检索 gold
   **不构成循环论证**。代价是标签带产品的偏好（模型认为什么算「知识点」），
   这一点写进结果的 caveat，不当成中立真值。

3. **不改产品库**：库文件、页图目录、user_id 全部独立，跑完可以直接删 `data/eval.db`。
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _env  # noqa: E402  必须早于 config/storage

from sqlalchemy import select  # noqa: E402

from parsers.ingestion import FileIngestionService  # noqa: E402
from services.file_points_service import FilePointsService  # noqa: E402
from storage.database import close_db, get_session, init_db  # noqa: E402
from storage.models import DocumentFile, Notebook, NotebookFile  # noqa: E402

MANIFEST = _env.BACKEND / "data" / "eval_manifest.json"


def discover(corpus_dir: Path) -> list[tuple[str, Path]]:
    """按字节 sha256 去重，返回 [(sha256, path)]，每个内容只留排序后第一个文件。"""
    groups: dict[str, list[Path]] = {}
    for path in sorted(corpus_dir.glob("*.pdf")):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        groups.setdefault(digest, []).append(path)
    picked = [(digest, paths[0]) for digest, paths in sorted(groups.items())]
    total = sum(len(v) for v in groups.values())
    print(f"[dedupe] {total} 个文件 → {len(picked)} 份不同内容")
    for digest, paths in sorted(groups.items(), key=lambda kv: -kv[1][0].stat().st_size):
        if len(paths) > 1:
            print(f"[dedupe]   {digest[:12]} 有 {len(paths)} 份副本，保留 {paths[0].name[:8]}")
    return picked


async def get_or_create_notebook() -> uuid.UUID:
    """返回 UUID 对象而不是 str：UuidCol 的绑定处理器要的是 UUID（它取 `.hex`），
    传字符串会在 flush 时炸 `'str' object has no attribute 'hex'`。"""
    async with get_session() as session:
        row = (
            await session.execute(
                select(Notebook.id).where(
                    Notebook.user_id == _env.EVAL_USER_ID,
                    Notebook.title == _env.EVAL_NOTEBOOK_TITLE,
                )
            )
        ).scalar_one_or_none()
        if row is not None:
            return uuid.UUID(str(row))
        notebook = Notebook(
            id=uuid.uuid4(),
            user_id=_env.EVAL_USER_ID,
            title=_env.EVAL_NOTEBOOK_TITLE,
            is_pinned=False,
        )
        session.add(notebook)
        await session.flush()
        return notebook.id


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reset", action="store_true", help="删掉评测库重建")
    parser.add_argument("--skip-points", action="store_true", help="只入库，不提炼知识点")
    parser.add_argument("--only", default=None, help="只处理文件名匹配该 glob 的文件")
    parser.add_argument(
        "--chat-backend",
        default="auto",
        choices=("auto", "env", "zhipu"),
        help="知识点提炼用哪个模型后端（默认 auto：先 .env，不通回落智谱）",
    )
    parser.add_argument("--chat-model", default=None, help="回落到智谱时用哪个模型")
    args = parser.parse_args()

    chat_backend = _env.ensure_chat_backend(args.chat_backend, args.chat_model)

    if args.reset and _env.DB_PATH.exists():
        for suffix in ("", "-wal", "-shm"):
            target = Path(str(_env.DB_PATH) + suffix)
            if target.exists():
                target.unlink()
        print(f"[reset] 已删除 {_env.DB_PATH}")

    await init_db()
    notebook_id = await get_or_create_notebook()
    print(f"[db] notebook_id={notebook_id}")

    picked = discover(_env.CORPUS_DIR)
    if args.only:
        picked = [(d, p) for d, p in picked if args.only in p.name]
        print(f"[filter] --only 后剩 {len(picked)} 份")

    ingestion = FileIngestionService()
    points = FilePointsService()
    started = time.time()

    results: list[dict] = []
    for index, (digest, path) in enumerate(picked, start=1):
        async with get_session() as session:
            existing = (
                await session.execute(
                    select(DocumentFile.id).where(
                        DocumentFile.user_id == _env.EVAL_USER_ID,
                        DocumentFile.sha256 == digest,
                    )
                )
            ).scalar_one_or_none()
        if existing is not None:
            print(f"[{index}/{len(picked)}] 跳过已入库 {path.name[:8]}")
            results.append({"sha256": digest, "file_id": str(existing), "skipped": True})
            continue

        file_id = uuid.uuid4()
        t0 = time.time()
        ingested = await ingestion.ingest(
            file_id=file_id,
            file_path=str(path),
            user_id=_env.EVAL_USER_ID,
            original_filename=path.name,
            sha256=digest,
            size=path.stat().st_size,
            category="material",
        )
        async with get_session() as session:
            session.add(
                NotebookFile(
                    id=uuid.uuid4(),
                    notebook_id=notebook_id,
                    file_id=file_id,
                    display_name=path.name,
                    is_enabled=True,
                )
            )
        print(
            f"[{index}/{len(picked)}] 入库 {path.name[:8]} "
            f"{ingested.chunk_count} 块 {time.time() - t0:.1f}s"
        )
        results.append(
            {
                "sha256": digest,
                "file_id": str(file_id),
                "filename": path.name,
                "chunks": ingested.chunk_count,
                "skipped": False,
            }
        )

    if args.skip_points:
        print("[points] --skip-points，跳过提炼")
    else:
        for index, item in enumerate(results, start=1):
            if item["skipped"]:
                continue
            t0 = time.time()
            status, point_ids = await points.ensure_file_points(
                str(item["file_id"]),
                str(notebook_id),
                deadline_at=time.monotonic() + 1800,
            )
            item["points_status"] = status
            item["points"] = len(point_ids)
            print(
                f"[points {index}/{len(results)}] {item['filename'][:8]} "
                f"status={status} 点={len(point_ids)} {time.time() - t0:.1f}s"
            )

    await close_db()

    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(
        json.dumps(
            {
                "user_id": _env.EVAL_USER_ID,
                "notebook_id": str(notebook_id),
                "chat_backend": chat_backend,
                "chunks": sum(i.get("chunks", 0) for i in results),
                "documents": results,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"[done] {time.time() - started:.1f}s，清单写到 {MANIFEST}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
