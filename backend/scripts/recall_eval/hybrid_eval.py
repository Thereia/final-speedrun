"""RECALL EVAL 步骤 5：双路召回（BM25 关键词 + 向量），用 RRF 融合，看能不能降噪。

用法（cwd 必须是 backend）：

    .venv/Scripts/python.exe scripts/recall_eval/hybrid_eval.py

**测三组，同一批知识点**：

1. 纯向量（现有链路，复用缓存，不花钱）
2. 纯 BM25（关键词单路）
3. 双路 RRF 融合

**BM25 的几个实现取舍**：

- **不装 jieba**：中文用字符二元组（“有界缓冲区” → 有界/界缓/缓冲/冲区）。分词器能更准，
  但引入一个依赖只为一次实验不值；二元组在短块上召回足够，代价是索引大一点。
- **b 参数取 1.0 而不是默认 0.75**：BM25 的长度归一化会让**短文档命中时得分虚高**。
  这批数据里 23% 的块不到 100 字，而它们正是要压掉的碎块；b=1.0 是全额归一化，
  短块的虚高最少。这个选择直接关系到“会不会换个地方犯同样的错”。
- **没有硬门槛**：某一路没结果就只贡献另一路，绝不清空。RRF 只决定顺序，不决定准入。

**RRF**：`分数 = Σ 1/(k + 排名)`，k 取 60（论文默认）。两路名次相加，不看原始分数——
因为余弦相似度和 BM25 分数不在同一个量纲上，直接加权相加没有意义。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _env  # noqa: E402
from evaluate import bootstrap_by_doc, load_gold, resolve_scope  # noqa: E402
from vectors import QueryVectorCache, search_with_cache  # noqa: E402

from sqlalchemy import text  # noqa: E402

from parsers.ingestion import FileIngestionService  # noqa: E402
from storage.database import close_db, get_session  # noqa: E402
from storage.dialect import uuid_param, uuid_text  # noqa: E402

CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")
WORD = re.compile(r"[a-z0-9]+")
CJK = re.compile(r"[\u4e00-\u9fff]")

# 上一轮实测出来"对什么都像"的 4 个碎块，只用来观测它们在关键词路排多低
HUB_PROBE = {
    "correct operation",
    "the procedure on the server.",
    "6.66",
    "are not available.",
}
K1 = 1.2
B = 1.0


def tokenize(text: str) -> list[str]:
    lowered = (text or "").lower()
    tokens = WORD.findall(lowered)
    for run in CJK_RUN.findall(lowered):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


class BM25:
    def __init__(self, documents: list[str]) -> None:
        self.n = len(documents)
        self.postings: dict[str, list[tuple[int, int]]] = {}
        self.lengths: list[int] = []
        for index, doc in enumerate(documents):
            tokens = tokenize(doc)
            self.lengths.append(len(tokens))
            counts: dict[str, int] = {}
            for token in tokens:
                counts[token] = counts.get(token, 0) + 1
            for token, freq in counts.items():
                self.postings.setdefault(token, []).append((index, freq))
        self.avg_len = (sum(self.lengths) / self.n) if self.n else 0.0

    def search(self, query: str, limit: int) -> list[tuple[int, float]]:
        scores: dict[int, float] = {}
        for token in set(tokenize(query)):
            postings = self.postings.get(token)
            if not postings:
                continue
            df = len(postings)
            idf = math.log(1 + (self.n - df + 0.5) / (df + 0.5))
            for index, freq in postings:
                norm = K1 * (1 - B + B * self.lengths[index] / (self.avg_len or 1))
                scores[index] = scores.get(index, 0.0) + idf * freq * (K1 + 1) / (freq + norm)
        ranked = sorted(scores.items(), key=lambda kv: -kv[1])[:limit]
        return ranked


def rrf(legs: list[list[str]], k: int = 60) -> list[str]:
    """每路给一个按名次排序的 key 列表，返回融合后的顺序。"""
    scores: dict[str, float] = {}
    for leg in legs:
        for rank, key in enumerate(leg, start=1):
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
    return [key for key, _ in sorted(scores.items(), key=lambda kv: -kv[1])]


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scope", default="teaching", choices=("teaching", "all"))
    parser.add_argument("--depth", type=int, default=50, help="每一路取多少条进融合")
    parser.add_argument("--bootstrap", type=int, default=2000)
    parser.add_argument("--limit-points", type=int, default=None, help="只跑前 N 个点（试跑用）")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    manifest = json.loads((_env.BACKEND / "data" / "eval_manifest.json").read_text("utf-8"))
    notebook_id = manifest["notebook_id"]
    allowed, excluded = resolve_scope(manifest, args.scope)
    points, n_chunks = await load_gold(notebook_id, allowed)
    scope_ids = sorted(allowed) if allowed is not None else None
    print(f"[data] {n_chunks} 块 / {len(points)} 个知识点（scope={args.scope}）")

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
    index_of = {key: i for i, key in enumerate(keys)}
    hub_index = {
        content: i for i, (_, content) in enumerate(keys) if content in HUB_PROBE
    }
    bm25 = BM25([content for _, content, _ in corpus])
    print(f"[bm25] 索引 {len(keys)} 块，平均 {bm25.avg_len:.0f} 个 token，"
          f"词表 {len(bm25.postings)}")

    service = FileIngestionService()
    cache = QueryVectorCache()
    started = time.time()
    per_point: list[dict] = []
    # 数「碎片有没有被关键词路压掉」：438 个查询里，它们一共进了几次 BM25 前 50
    hub_appearances: dict[str, int] = {content: 0 for content in HUB_PROBE}

    ordered_points = sorted(points.items())
    if args.limit_points:
        ordered_points = ordered_points[: args.limit_points]
    for number, (point_id, entry) in enumerate(ordered_points, start=1):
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
        bm25_hits = bm25.search(entry["name"], args.depth)
        bm25_keys = [keys[i] for i, _ in bm25_hits]

        if bm25_hits:
            present = {i for i, _ in bm25_hits}
            for content, hub_i in hub_index.items():
                if hub_i in present:
                    hub_appearances[content] += 1

        merged = rrf([vector_keys, bm25_keys])

        def score(ranked: list[str]) -> dict:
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
            return {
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

        row = {"point_id": point_id, "name": entry["name"], "doc": entry["doc"],
               "gold_size": len(gold), "name_is_cjk": bool(CJK.search(entry["name"]))}
        for label, ranked in (("vector", vector_keys), ("bm25", bm25_keys), ("hybrid", merged)):
            for key, value in score(ranked).items():
                row[f"{label}_{key}"] = value
        row["gold_is_cjk"] = bool(CJK.search("".join(content for _, content in gold)))
        per_point.append(row)
        if number % 50 == 0:
            print(f"[run] {number}/{len(ordered_points)}  {time.time() - started:.0f}s", flush=True)

    await close_db()

    def summarize(label: str) -> dict:
        return {
            "recall1": round(statistics.fmean(p[f"{label}_recall1"] for p in per_point), 4),
            "recall5": round(statistics.fmean(p[f"{label}_recall5"] for p in per_point), 4),
            "hit5": round(statistics.fmean(p[f"{label}_hit5"] for p in per_point), 4),
            "mrr10": round(statistics.fmean(p[f"{label}_mrr10"] for p in per_point), 4),
            "doc_hit5": round(statistics.fmean(p[f"{label}_doc_hit5"] for p in per_point), 4),
            "page_hit5": round(statistics.fmean(p[f"{label}_page_hit5"] for p in per_point), 4),
        }

    print()
    print(f"{'指标':<16}{'纯向量':>10}{'纯 BM25':>10}{'双路 RRF':>10}")
    print("-" * 48)
    summary = {}
    for label in ("vector", "bm25", "hybrid"):
        summary[label] = summarize(label)
    for key in ("recall1", "recall5", "hit5", "mrr10", "doc_hit5", "page_hit5"):
        print(
            f"{key:<16}{summary['vector'][key]:>10.4f}"
            f"{summary['bm25'][key]:>10.4f}{summary['hybrid'][key]:>10.4f}"
        )

    hybrid_rows = [
        {**{"doc": p["doc"]}, "recall5": p["hybrid_recall5"], "hit5": p["hybrid_hit5"]}
        for p in per_point
    ]
    lo, hi = bootstrap_by_doc(hybrid_rows, "recall5", args.bootstrap)
    print(f"\n双路 Recall@5 的 95% 区间（按文档聚类）：[{lo:.4f}, {hi:.4f}]")

    print("\n按「提问语言 × 材料语言」拆（Recall@5）：")
    buckets: dict[str, list[dict]] = {}
    for row in per_point:
        name = "中文名" if row["name_is_cjk"] else "英文名"
        gold = "中文材料" if row["gold_is_cjk"] else "英文材料"
        buckets.setdefault(f"{name}+{gold}", []).append(row)
    print(f"{'组合':<20}{'知识点':>7}{'纯向量':>9}{'纯BM25':>9}{'双路':>9}")
    for label, rows in sorted(buckets.items()):
        print(
            f"{label:<20}{len(rows):>7}"
            f"{statistics.fmean(r['vector_recall5'] for r in rows):>9.3f}"
            f"{statistics.fmean(r['bm25_recall5'] for r in rows):>9.3f}"
            f"{statistics.fmean(r['hybrid_recall5'] for r in rows):>9.3f}"
        )

    print("\n配对比较（同一批知识点，按文档聚类 bootstrap）：")
    print(f"{'对比':<24}{'差值':>9}  {'95% 区间':>22}{'不一致对':>10}{'McNemar p':>11}")
    for base_label, new_label in (("vector", "bm25"), ("vector", "hybrid"), ("bm25", "hybrid")):
        deltas = [
            {"doc": p["doc"], "delta": p[f"{new_label}_recall5"] - p[f"{base_label}_recall5"]}
            for p in per_point
        ]
        lo2, hi2 = bootstrap_by_doc(deltas, "delta", args.bootstrap)
        mean_delta = statistics.fmean(d["delta"] for d in deltas)
        only_base = sum(1 for p in per_point if p[f"{base_label}_hit5"] and not p[f"{new_label}_hit5"])
        only_new = sum(1 for p in per_point if p[f"{new_label}_hit5"] and not p[f"{base_label}_hit5"])
        n = only_base + only_new
        if n:
            tail = sum(math.comb(n, k) for k in range(0, min(only_base, only_new) + 1))
            p_value = min(1.0, 2 * tail / (2**n))
        else:
            p_value = 1.0
        print(
            f"{base_label + ' → ' + new_label:<24}{mean_delta:>+9.4f}"
            f"  [{lo2:+.4f}, {hi2:+.4f}]{n:>10}{p_value:>11.4f}"
        )

    if hub_index:
        print(
            f"\n4 个 hub 碎块在 {len(per_point)} 个查询里进 BM25 前 {args.depth} 的次数"
            f"（对比：向量前 5 的次数是 287 / 203 / 106 / 78）："
        )
        for content, count in sorted(hub_appearances.items(), key=lambda kv: -kv[1]):
            print(f"  {count:5d} 次  {content!r}")

    out = Path(args.out) if args.out else _env.BACKEND / "data" / f"eval_recall_hybrid_{args.scope}.json"
    out.write_text(
        json.dumps(
            {"summary": summary, "config": {"depth": args.depth, "k1": K1, "b": B,
                                            "rrf_k": 60, "scope": args.scope},
             "excluded_documents": excluded, "per_point": per_point},
            ensure_ascii=False, indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\n[done] 明细写到 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
