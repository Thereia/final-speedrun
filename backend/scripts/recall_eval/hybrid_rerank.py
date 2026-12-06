"""RECALL EVAL 步骤 6：双路召回 + 重排，测最终形态。

用法（cwd 必须是 backend）：

    .venv/Scripts/python.exe scripts/recall_eval/hybrid_rerank.py
    .venv/Scripts/python.exe scripts/recall_eval/hybrid_rerank.py --rerank llm --chat-model glm-4-flash
    .venv/Scripts/python.exe scripts/recall_eval/hybrid_rerank.py --rerank none   # 只出候选，不重排

链路：向量 top-N + BM25 top-N → RRF 融合 → 取前 `--candidates` 条 → 重排 → 前 5。

**和被比较的那几组口径一致**：相同的 438 个知识点、相同的 teaching 语料、相同的判分方式。
所以产物可以直接喂给 `compare.py`，与
`eval_recall_name_teaching.json`（纯向量）和 `eval_recall_rerank_teaching.json`（向量+重排）配对。

**已知的方法学缺陷**：重排模型（LLM）即使 temperature=0 也不是完全确定的，所以
「向量+重排 → 双路+重排」这个配对里混入了重排采样噪声。要彻底消掉得给重排结果做缓存
（按 query + 候选列表哈希），这次没做，写在这里免得以后把噪声当信号。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _env  # noqa: E402
from evaluate import bootstrap_by_doc, load_gold, resolve_scope  # noqa: E402
from hybrid_eval import BM25, rrf  # noqa: E402
from rerank_eval import llm_rank, rerank  # noqa: E402
from vectors import QueryVectorCache, search_with_cache  # noqa: E402

from sqlalchemy import text  # noqa: E402

from config import get_settings  # noqa: E402
from llm.chat import _make_http_client  # noqa: E402
from parsers.ingestion import FileIngestionService  # noqa: E402
from storage.database import close_db, get_session  # noqa: E402
from storage.dialect import uuid_param, uuid_text  # noqa: E402

CJK = re.compile(r"[\u4e00-\u9fff]")


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scope", default="teaching", choices=("teaching", "all"))
    parser.add_argument("--depth", type=int, default=50, help="每一路召回的条数")
    parser.add_argument("--candidates", type=int, default=30, help="融合后交给重排的候选数")
    parser.add_argument("--rerank", default="llm", choices=("llm", "rerank-pro", "none"))
    parser.add_argument("--chat-model", default=None)
    parser.add_argument("--limit-points", type=int, default=None)
    parser.add_argument("--bootstrap", type=int, default=2000)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    if args.rerank == "llm":
        print(f"[chat] {_env.ensure_chat_backend('auto', args.chat_model)}")

    manifest = json.loads((_env.BACKEND / "data" / "eval_manifest.json").read_text("utf-8"))
    notebook_id = manifest["notebook_id"]
    allowed, excluded = resolve_scope(manifest, args.scope)
    points, n_chunks = await load_gold(notebook_id, allowed)
    scope_ids = sorted(allowed) if allowed is not None else None
    print(
        f"[data] {n_chunks} 块 / {len(points)} 个知识点；"
        f"双路各 {args.depth} 条 → 融合取 {args.candidates} → 重排取 5（rerank={args.rerank}）"
    )

    async with get_session() as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT c.file_id AS file_id, c.content AS content, c.page_number AS page
                      FROM chunks c JOIN notebook_files nf ON nf.file_id = c.file_id
                     WHERE nf.notebook_id = :n AND nf.is_enabled
                    """
                ),
                {"n": uuid_param(notebook_id)},
            )
        ).mappings().all()
    corpus = [
        (uuid_text(row["file_id"]), row["content"], row["page"])
        for row in rows
        if allowed is None or uuid_text(row["file_id"]) in allowed
    ]
    keys = [(doc, content) for doc, content, _ in corpus]
    pages = {key: page for (doc, content, page), key in zip(corpus, keys)}
    bm25 = BM25([content for _, content, _ in corpus])

    service = FileIngestionService()
    cache = QueryVectorCache()
    started = time.time()
    per_point: list[dict] = []
    skipped: list[dict] = []
    bm25_only_hits = 0

    ordered = sorted(points.items())
    if args.limit_points:
        ordered = ordered[: args.limit_points]

    with _make_http_client() as client:
        for number, (point_id, entry) in enumerate(ordered, start=1):
            gold = entry["gold"]
            gold_docs = {key[0] for key in gold}
            gold_pages = entry.get("gold_pages") or {}

            vector_rows = await search_with_cache(
                service,
                cache,
                query=entry["name"],
                notebook_id=notebook_id,
                user_id=manifest["user_id"],
                limit=args.depth,
                file_ids=scope_ids,
            )
            vector_keys = [(uuid_text(r["file_id"]), r["content"]) for r in vector_rows]
            bm25_keys = [keys[i] for i, _ in bm25.search(entry["name"], args.depth)]

            fused = rrf([vector_keys, bm25_keys])[: args.candidates]
            bm25_only_hits += len(set(bm25_keys) - set(vector_keys))
            documents = [content[:300] for _, content in fused]

            if args.rerank == "none":
                ranked = fused
            else:
                try:
                    if args.rerank == "llm":
                        picks = await asyncio.to_thread(
                            llm_rank, entry["name"], documents, 5
                        )
                    else:
                        picks = await asyncio.to_thread(
                            rerank, client, entry["name"], documents, 5
                        )
                except Exception as exc:  # noqa: BLE001
                    skipped.append({"name": entry["name"], "error": f"{type(exc).__name__}: {exc}"[:160]})
                    print(f"[skip] 重排失败，剔除该点 {entry['name']!r}: {exc}"[:200])
                    continue
                ranked = [fused[i] for i in picks]
                if args.rerank == "llm":
                    time.sleep(0.05)

            top5 = ranked[:5]
            recall = {k: len([x for x in ranked[:k] if x in gold]) / len(gold) for k in _env.K_LIST}
            hits = [pos for pos, key in enumerate(ranked, start=1) if key in gold]
            page_hit = 0
            for key in top5:
                gp = gold_pages.get(key[0])
                if gp and pages.get(key) is not None:
                    if any(abs(int(pages[key]) - p) <= 1 for p in gp):
                        page_hit = 1
                        break
            per_point.append(
                {
                    "point_id": point_id,
                    "name": entry["name"],
                    "doc": entry["doc"],
                    "gold_size": len(gold),
                    "top1": int(recall[1] > 0),
                    "hit5": int(recall[5] > 0),
                    "recall1": recall[1],
                    "recall5": recall[5],
                    "mrr10": (1.0 / hits[0]) if hits else 0.0,
                    "rank": hits[0] if hits else None,
                    "doc_hit5": int(any(key[0] in gold_docs for key in top5)),
                    "doc_recall5": len({key[0] for key in top5} & gold_docs) / len(gold_docs),
                    "page_hit5": page_hit,
                }
            )
            if number % 50 == 0:
                print(f"[run] {number}/{len(ordered)}  {time.time() - started:.0f}s", flush=True)

    await close_db()

    if not per_point:
        raise SystemExit("没有任何知识点通过，检查重排是否全部失败")

    summary = {
        "pipeline": f"hybrid(depth={args.depth}) → fused {args.candidates} → rerank={args.rerank}",
        "scope": args.scope,
        "chunks": n_chunks,
        "documents": len({p["doc"] for p in per_point}),
        "points": len(per_point),
        "skipped": skipped,
        "recall1": round(statistics.fmean(p["recall1"] for p in per_point), 4),
        "recall5": round(statistics.fmean(p["recall5"] for p in per_point), 4),
        "hit1": round(statistics.fmean(p["top1"] for p in per_point), 4),
        "hit5": round(statistics.fmean(p["hit5"] for p in per_point), 4),
        "mrr10": round(statistics.fmean(p["mrr10"] for p in per_point), 4),
        "doc_hit5": round(statistics.fmean(p["doc_hit5"] for p in per_point), 4),
        "page_hit5": round(statistics.fmean(p["page_hit5"] for p in per_point), 4),
        "recall5_ci95_cluster": [round(x, 4) for x in bootstrap_by_doc(per_point, "recall5", args.bootstrap)],
        "hit5_ci95_cluster": [round(x, 4) for x in bootstrap_by_doc(per_point, "hit5", args.bootstrap)],
        "bm25_only_candidates_per_query": round(bm25_only_hits / max(1, len(per_point)), 1),
    }

    print()
    print(f"{'指标':<20}{'值':>9}  {'95% 区间(按文档聚类)':>24}")
    print("-" * 56)
    print(f"{'Recall@1':<20}{summary['recall1']:>9.4f}")
    print(f"{'Recall@5':<20}{summary['recall5']:>9.4f}  {summary['recall5_ci95_cluster']}")
    print(f"{'Hit@5':<20}{summary['hit5']:>9.4f}  {summary['hit5_ci95_cluster']}")
    print(f"{'MRR@10':<20}{summary['mrr10']:>9.4f}")
    print(f"{'文件级 Hit@5':<19}{summary['doc_hit5']:>9.4f}")
    print(f"{'邻页容差 Hit@5':<18}{summary['page_hit5']:>9.4f}")
    print(
        f"\n耗时 {time.time() - started:.0f}s，{len(per_point)} 个知识点"
        f"（剔除 {len(skipped)}）"
    )
    print(f"平均每个查询有 {summary['bm25_only_candidates_per_query']} 条候选是关键词路独有的")

    out = (
        Path(args.out)
        if args.out
        else _env.BACKEND / "data" / f"eval_recall_hybridrerank_{args.scope}.json"
    )
    out.write_text(
        json.dumps({"summary": summary, "per_point": per_point}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[done] 明细写到 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
