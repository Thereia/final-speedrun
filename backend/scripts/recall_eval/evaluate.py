
from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _env  # noqa: E402

from sqlalchemy import text  # noqa: E402

from config import model_overrides  # noqa: E402
from parsers.ingestion import FileIngestionService  # noqa: E402
from storage.database import close_db, get_session  # noqa: E402
from storage.dialect import uuid_param, uuid_text  # noqa: E402
from vectors import QueryVectorCache  # noqa: E402

GOLD_SQL = text(
    """
    SELECT p.id AS point_id, p.name AS name,
           c.file_id AS file_id, c.content AS content,
           c.page_number AS page_number
      FROM notebook_knowledge_points p
      JOIN knowledge_point_evidence e ON e.point_id = p.id
      JOIN chunks c ON c.id = e.chunk_id
     WHERE p.notebook_id = :notebook_id
       AND e.chunk_id IS NOT NULL
    """
)


def _pct(values: list[float], q: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return float("nan")
    index = min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))
    return ordered[index]


def resolve_scope(manifest: dict, scope: str) -> tuple[set[str] | None, list[dict]]:
    documents = [d for d in manifest["documents"] if not d.get("skipped")]
    if scope == "all":
        return None, []

    matched: dict[str, dict] = {}
    for prefix, reason in _env.EXCLUDED_DOCS.items():
        hits = [d for d in documents if d["sha256"].startswith(prefix)]
        if len(hits) != 1:
            raise SystemExit(
                f"排除表里的 {prefix} 匹配到 {len(hits)} 份文档，语料变了，先核对"
            )
        matched[prefix] = {**hits[0], "reason": reason}

    allowed = {d["file_id"] for d in documents if d["sha256"] not in {
        m["sha256"] for m in matched.values()
    }}
    excluded = [
        {"file_id": m["file_id"], "reason": m["reason"], "chunks": m["chunks"]}
        for m in matched.values()
    ]
    return allowed, excluded


async def load_gold(
    notebook_id: str, allowed: set[str] | None = None
) -> tuple[dict[str, dict], int]:
    param = uuid_param(notebook_id)
    async with get_session() as session:
        rows = (await session.execute(GOLD_SQL, {"notebook_id": param})).mappings().all()
        chunk_rows = (
            await session.execute(
                text(
                    """
                    SELECT c.file_id AS file_id, count(*) AS n FROM chunks c
                      JOIN notebook_files nf ON nf.file_id = c.file_id
                     WHERE nf.notebook_id = :notebook_id AND nf.is_enabled
                     GROUP BY c.file_id
                    """
                ),
                {"notebook_id": param},
            )
        ).mappings().all()

    n_chunks = sum(
        int(row["n"])
        for row in chunk_rows
        if allowed is None or uuid_text(row["file_id"]) in allowed
    )
    if allowed is not None:
        rows = [row for row in rows if uuid_text(row["file_id"]) in allowed]

    points: dict[str, dict] = {}
    for row in rows:
        entry = points.setdefault(
            str(row["point_id"]), {"name": row["name"], "gold": set(), "docs": {}}
        )
        key = (uuid_text(row["file_id"]), row["content"])
        entry["gold"].add(key)
        entry["docs"][key[0]] = entry["docs"].get(key[0], 0) + 1
        if row["page_number"] is not None:
            entry.setdefault("gold_pages", {}).setdefault(key[0], set()).add(
                int(row["page_number"])
            )

    for entry in points.values():
        entry["doc"] = max(entry["docs"].items(), key=lambda kv: kv[1])[0]
        entry.pop("docs")
    return points, int(n_chunks)


def bootstrap_by_doc(per_point: list[dict], key: str, rounds: int, seed: int = 20261203):
    if not per_point:
        return (float("nan"), float("nan"))
    by_doc: dict[str, list[float]] = {}
    for item in per_point:
        by_doc.setdefault(item["doc"], []).append(item[key])
    docs = sorted(by_doc)
    rng = random.Random(seed)
    means = []
    for _ in range(rounds):
        sample = [rng.choice(docs) for _ in docs]
        values = [v for doc in sample for v in by_doc[doc]]
        if values:
            means.append(statistics.fmean(values))
    return (_pct(means, 0.025), _pct(means, 0.975))


async def score_point(
    service: FileIngestionService,
    point: dict,
    query: str,
    limit: int,
    file_ids: list[str] | None = None,
    hybrid: bool = False,
    cache=None,
) -> dict:
    if hybrid:
        vector = cache.get(query)
        if vector is None:
            vector = await asyncio.to_thread(
                service.embedding_service.embed_text,
                query,
                deadline_at=time.monotonic() + 30.0,
            )
            cache.put(query, vector)
        rows = await service.vector_store.search(
            vector,
            notebook_id=point["notebook_id"],
            user_id=point["user_id"],
            limit=limit,
            file_ids=file_ids,
            query_text=query,
        )
    else:
        rows = await service.search(
            query=query,
            notebook_id=point["notebook_id"],
            user_id=point["user_id"],
            limit=limit,
            file_ids=file_ids,
        )
    seen = [(uuid_text(row["file_id"]), row["content"]) for row in rows]
    gold: set = point["gold"]

    hits = [index for index, key in enumerate(seen, start=1) if key in gold]
    recall = {k: (len([key for key in seen[:k] if key in gold]) / len(gold)) for k in _env.K_LIST}
    gold_docs = {key[0] for key in gold}
    doc_hit5 = int(any(key[0] in gold_docs for key in seen[:5]))
    doc_recall5 = len({key[0] for key in seen[:5]} & gold_docs) / len(gold_docs)
    page_hit5 = 0
    gold_pages = point.get("gold_pages") or {}
    for row in rows[:5]:
        doc = uuid_text(row["file_id"])
        pages = gold_pages.get(doc)
        if not pages or row["page_number"] is None:
            continue
        if any(abs(int(row["page_number"]) - page) <= 1 for page in pages):
            page_hit5 = 1
            break
    return {
        "point_id": point["point_id"],
        "name": point["name"],
        "doc": point["doc"],
        "gold_size": len(gold),
        "top1": int(recall[1] > 0) if gold else 0,
        "hit5": int(recall[5] > 0) if gold else 0,
        "recall1": recall[1],
        "recall5": recall[5],
        "mrr10": (1.0 / hits[0]) if hits else 0.0,
        "rank": hits[0] if hits else None,
        "doc_hit5": doc_hit5,
        "doc_recall5": doc_recall5,
        "page_hit5": page_hit5,
    }


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--query-mode", default="name", choices=("name", "question"))
    parser.add_argument("--questions", default=None, help="--query-mode question 时的题目文件")
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--bootstrap", type=int, default=2000)
    parser.add_argument("--out", default=None)
    parser.add_argument(
        "--hybrid",
        action="store_true",
        help="走改造后的混合检索（向量 + 关键词融合），验证产品链路而不只是向量腿",
    )
    parser.add_argument(
        "--scope",
        default="teaching",
        choices=("teaching", "all"),
        help="teaching = 去掉试卷与课程介绍（默认）；all = 全语料，用来对照清洗效果",
    )
    args = parser.parse_args()

    manifest = json.loads((_env.BACKEND / "data" / "eval_manifest.json").read_text("utf-8"))
    notebook_id = manifest["notebook_id"]
    user_id = manifest["user_id"]

    allowed, excluded = resolve_scope(manifest, args.scope)
    points, n_chunks = await load_gold(notebook_id, allowed)
    if not points:
        raise SystemExit("没有知识点证据行，先跑 ingest.py（去掉 --skip-points）")
    scope_ids = sorted(allowed) if allowed is not None else None
    print(
        f"[data] {n_chunks} 块 / {len(points)} 个带证据的知识点 / "
        f"{len(scope_ids) if scope_ids else len(manifest['documents'])} 份文档（scope={args.scope}）"
    )
    for item in excluded:
        print(f"[exclude] {item['file_id'][:8]} {item['chunks']:3d} 块  {item['reason']}")

    questions: dict[str, str] = {}
    if args.query_mode == "question":
        path = Path(args.questions) if args.questions else _env.BACKEND / "data" / "eval_questions.json"
        questions = json.loads(path.read_text("utf-8"))
        missing = [pid for pid in points if pid not in questions]
        if missing:
            raise SystemExit(f"题目文件缺 {len(missing)} 个知识点，先跑 gen_questions.py")

    service = FileIngestionService()
    cache = QueryVectorCache() if args.hybrid else None
    results: list[dict] = []
    for index, (point_id, entry) in enumerate(sorted(points.items()), start=1):
        query = questions[point_id] if questions else entry["name"]
        results.append(
            await score_point(
                service,
                {
                    **entry,
                    "point_id": point_id,
                    "notebook_id": notebook_id,
                    "user_id": user_id,
                },
                query,
                args.limit,
                scope_ids,
                args.hybrid,
                cache,
            )
        )
        if index % 50 == 0:
            print(f"[run] {index}/{len(points)}")

    await close_db()

    gold_sizes = [item["gold_size"] for item in results]
    single = [item for item in results if item["gold_size"] == 1]
    at_most = [item for item in results if item["gold_size"] <= _env.MAX_GOLD_FOR_FULL_RECALL]
    random_baseline = statistics.fmean(
        min(item["gold_size"], 5) / n_chunks for item in results
    )

    overrides = model_overrides()
    summary = {
        "query_mode": args.query_mode,
        "scope": args.scope,
        "hybrid": bool(args.hybrid),
        "excluded_documents": excluded,
        "chat_backend": str(manifest.get("chat_backend")),
        "chat_model": overrides.get("chat_model", ""),
        "chat_base_url": overrides.get("chat_base_url", ""),
        "chunks": n_chunks,
        "documents": len({item["doc"] for item in results}),
        "points": len(results),
        "gold_size": {
            "min": min(gold_sizes),
            "median": statistics.median(gold_sizes),
            "max": max(gold_sizes),
            "mean": round(statistics.fmean(gold_sizes), 2),
        },
        "recall1": round(statistics.fmean(i["recall1"] for i in results), 4),
        "recall5": round(statistics.fmean(i["recall5"] for i in results), 4),
        "hit1": round(statistics.fmean(i["top1"] for i in results), 4),
        "hit5": round(statistics.fmean(i["hit5"] for i in results), 4),
        "mrr10": round(statistics.fmean(i["mrr10"] for i in results), 4),
        "doc_hit5": round(statistics.fmean(i["doc_hit5"] for i in results), 4),
        "doc_recall5": round(statistics.fmean(i["doc_recall5"] for i in results), 4),
        "page_hit5": round(statistics.fmean(i["page_hit5"] for i in results), 4),
        "page_hit5_ci95_cluster": [
            round(x, 4) for x in bootstrap_by_doc(results, "page_hit5", args.bootstrap)
        ],
        "recall5_ci95_cluster": [round(x, 4) for x in bootstrap_by_doc(results, "recall5", args.bootstrap)],
        "hit5_ci95_cluster": [round(x, 4) for x in bootstrap_by_doc(results, "hit5", args.bootstrap)],
        "recall5_single_gold": round(statistics.fmean(i["recall5"] for i in single), 4) if single else None,
        "recall5_gold_le5": round(statistics.fmean(i["recall5"] for i in at_most), 4) if at_most else None,
        "random_baseline_recall5": round(random_baseline, 4),
        "docs_in_bucket": {
            doc: {
                "points": len(bucket),
                "recall5": round(statistics.fmean(i["recall5"] for i in bucket), 4),
            }
            for doc, bucket in _group_by_doc(results).items()
        },
    }

    print()
    print(f"{'指标':<26}{'值':>8}  {'95% 区间(按文档聚类)':>22}")
    print("-" * 60)
    print(f"{'Recall@1':<26}{summary['recall1']:>8.4f}")
    print(f"{'Recall@5':<26}{summary['recall5']:>8.4f}  {summary['recall5_ci95_cluster']}")
    print(f"{'Hit@1':<26}{summary['hit1']:>8.4f}")
    print(f"{'Hit@5':<26}{summary['hit5']:>8.4f}  {summary['hit5_ci95_cluster']}")
    print(f"{'MRR@10':<26}{summary['mrr10']:>8.4f}")
    print(f"{'文件级 Hit@5':<25}{summary['doc_hit5']:>8.4f}")
    print(f"{'邻页容差 Hit@5':<24}{summary['page_hit5']:>8.4f}  {summary['page_hit5_ci95_cluster']}")
    print(f"{'随机基线 Recall@5':<24}{summary['random_baseline_recall5']:>8.4f}")
    print(f"{'单 gold 的 Recall@5':<24}{summary['recall5_single_gold']:>8.4f}" if single else "")
    print(f"{'gold<=5 的 Recall@5':<24}{summary['recall5_gold_le5']:>8.4f}" if at_most else "")
    print(f"\ngold 数：min={summary['gold_size']['min']} "
          f"median={summary['gold_size']['median']} max={summary['gold_size']['max']} "
          f"mean={summary['gold_size']['mean']}")
    print(f"文档数（聚类数）={summary['documents']}，知识点数={summary['points']}")

    out = (
        Path(args.out)
        if args.out
        else _env.BACKEND
        / "data"
        / f"eval_recall_{args.query_mode}_{args.scope}{'_hybrid' if args.hybrid else ''}.json"
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps({"summary": summary, "per_point": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"\n[done] 明细写到 {out}")
    return 0


def _group_by_doc(results: list[dict]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for item in results:
        grouped.setdefault(item["doc"], []).append(item)
    return grouped


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
