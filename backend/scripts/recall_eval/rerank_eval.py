"""RECALL EVAL 步骤 4：给向量检索加一层重排，测它到底能把 Recall@5 抬多少。

用法（cwd 必须是 backend）：

    .venv/Scripts/python.exe scripts/recall_eval/rerank_eval.py
    .venv/Scripts/python.exe scripts/recall_eval/rerank_eval.py --depth 50 --top 5

**测的是哪一层**：向量检索先捞 `--depth` 条候选，再交给智谱 `rerank-pro` 重排，
取前 `--top` 条计算指标。不碰产品代码，纯实验。

**为什么必须用 `rerank-pro` 而不是 `rerank`**：实测 `rerank` 对四条候选给出
1.0000 / 1.0000 / 0.9996 / 0.9979——完全不区分；`rerank-pro` 对同样四条给出
0.9868 / 0.9466 / 0.00022 / 0.00005。前者的排序等于没排。

**`--backend llm` 是备用通道**：智谱 `rerank` / `rerank-pro` 都按资源包计费，
资源包耗尽时返回 `429 1113 余额不足`（注意它是 429，不是 402/403）。同一时间
chat 与 embedding 走的是账户余额、仍然可用，所以用 chat 模型当重排器顶上：
把带编号的候选一次性给它，要它回 JSON 的前 5 个序号。测的仍是「重排有没有用」
这件事，只是重排器换了，结果标注为 `llm-rerank`，不与 `rerank-pro` 混为一谈。

**为什么给每条候选加 `[序号] ` 前缀**：`rerank-pro` 的响应里只回 `document`
文本、**不回 index**（`rerank` 才回 index）。不加前缀就没法把结果映射回候选，
而候选之间可能存在重复正文。前缀是本次实测的映射手段，会带来一点打分扰动，
这一条写进报告。

产物格式与 `evaluate.py` 一致，所以可以直接接 `compare.py` 做配对检验。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _env  # noqa: E402
from evaluate import (  # noqa: E402
    bootstrap_by_doc,
    load_gold,
    resolve_scope,
)

from vectors import QueryVectorCache, search_with_cache  # noqa: E402

from config import ZHIPU_OPENAI_BASE_URL, get_chat_client, get_settings  # noqa: E402
from llm.chat import _make_http_client  # noqa: E402
from parsers.ingestion import FileIngestionService  # noqa: E402
from storage.database import close_db  # noqa: E402
from storage.dialect import uuid_text  # noqa: E402

RERANK_URL = ZHIPU_OPENAI_BASE_URL.rstrip("/") + "/rerank"
MARKER = re.compile(r"^\[(\d+)\] ")
DOC_CHARS = 300


RETRY_STATUS = {429, 500, 502, 503, 504}


def rerank(client, query: str, documents: list[str], top: int, attempts: int = 4) -> list[int]:
    """返回重排后的候选下标（按相关度降序），最多 top 个。

    429 / 5xx 要退避重试，**不能兜底成「按向量顺序」**：那样跑出来的指标与纯向量
    一模一样，而脚本不会报错，等于悄悄把实验变成了一次无效重跑（第一次就踩到了）。
    重试仍失败就抛出去，由调用方把这个知识点整个排除并记数。
    """
    payload_docs = [f"[{index}] {text}" for index, text in enumerate(documents)]
    last_error = ""
    for attempt in range(1, attempts + 1):
        response = client.post(
            RERANK_URL,
            headers={"Authorization": f"Bearer {get_settings().zhipu_api_key}"},
            json={"model": "rerank-pro", "query": query, "documents": payload_docs, "top_n": top},
            timeout=60,
        )
        if response.status_code in RETRY_STATUS:
            last_error = f"HTTP {response.status_code}"
            time.sleep(min(8.0, 2.0**attempt))
            continue
        response.raise_for_status()
        results = response.json()["results"]
        # 不信「服务端已排好序」：显式按分数降序排。被限流时实测会拿到一批同分
        # 结果（顺序即入参顺序），那样算出来的指标与纯向量逐位相同，而脚本不报错。
        results = sorted(results, key=lambda item: -float(item.get("relevance_score") or 0.0))
        scores = [float(item.get("relevance_score") or 0.0) for item in results]
        if len(results) < 2 or max(scores) - min(scores) < 1e-9:
            last_error = f"退化响应（{len(results)} 条，分数无区分）"
            time.sleep(min(8.0, 2.0**attempt))
            continue
        break
    else:
        raise RuntimeError(f"重排重试 {attempts} 次仍失败：{last_error}")

    ordered: list[int] = []
    for item in results:
        match = MARKER.match(item.get("document") or "")
        if match is None:
            # 兜底：按正文精确匹配（前缀被服务端改写时才会走到这里）
            text = item.get("document")
            if text in payload_docs:
                ordered.append(payload_docs.index(text))
            continue
        ordered.append(int(match.group(1)))
    return ordered[:top]


LLM_PROMPT = """你是检索结果重排器。用户的查询是一个知识点名称：{query}

下面是同一批材料里检索出的候选片段，带编号：

{candidates}

从中选出与这个知识点最相关的 {top} 个，按相关度从高到低排列。
只输出 JSON，不要解释：{{"top": [编号, 编号, ...]}}"""


def llm_rank(query: str, documents: list[str], top: int) -> list[int]:
    """用 chat 模型重排。解析失败就抛，由调用方排除该点——不兜底成原顺序。"""
    client = get_chat_client()
    listing = "\n".join(f"[{i}] {text}" for i, text in enumerate(documents))
    raw = client.text(
        [{"role": "user", "content": LLM_PROMPT.format(query=query, candidates=listing, top=top)}],
        temperature=0.0,
        max_tokens=200,
        deadline_at=time.monotonic() + 90,
        stage="recall_eval_llm_rerank",
    )
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if match is None:
        raise ValueError(f"没有 JSON：{raw[:80]!r}")
    picks = [int(x) for x in json.loads(match.group(0)).get("top") or []]
    picks = [x for x in dict.fromkeys(picks) if 0 <= x < len(documents)]
    if not picks:
        raise ValueError(f"序号全非法：{raw[:80]!r}")
    return picks[:top]


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--depth", type=int, default=50, help="向量检索先捞多少条候选")
    parser.add_argument("--top", type=int, default=5, help="重排后取前几条算指标")
    parser.add_argument("--scope", default="teaching", choices=("teaching", "all"))
    parser.add_argument("--bootstrap", type=int, default=2000)
    parser.add_argument("--limit-points", type=int, default=None, help="只跑前 N 个点（试跑用）")
    parser.add_argument(
        "--backend",
        default="rerank-pro",
        choices=("rerank-pro", "llm"),
        help="rerank-pro = 智谱重排接口；llm = 用 chat 模型重排（重排资源包不可用时）",
    )
    parser.add_argument("--chat-model", default=None, help="--backend llm 时用哪个 chat 模型")
    parser.add_argument("--sleep", type=float, default=0.2, help="两次重排之间的间隔，防 429")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    if args.backend == "llm":
        # .env 的 CHAT_* 指向的转发通道密钥已失效，探不通就回落智谱
        print(f"[chat] {_env.ensure_chat_backend('auto', args.chat_model)}")

    manifest = json.loads((_env.BACKEND / "data" / "eval_manifest.json").read_text("utf-8"))
    notebook_id = manifest["notebook_id"]
    allowed, excluded = resolve_scope(manifest, args.scope)
    points, n_chunks = await load_gold(notebook_id, allowed)
    scope_ids = sorted(allowed) if allowed is not None else None
    print(
        f"[data] {n_chunks} 块 / {len(points)} 个知识点（scope={args.scope}），"
        f"候选深度 {args.depth} → 重排取 {args.top}"
    )

    service = FileIngestionService()
    cache = QueryVectorCache()
    results: list[dict] = []
    skipped: list[dict] = []
    started = time.time()
    with _make_http_client() as client:
        ordered_points = sorted(points.items())
        if args.limit_points:
            ordered_points = ordered_points[: args.limit_points]
        for index, (point_id, entry) in enumerate(ordered_points, start=1):
            candidates = await search_with_cache(
                service,
                cache,
                query=entry["name"],
                notebook_id=notebook_id,
                user_id=manifest["user_id"],
                limit=args.depth,
                file_ids=scope_ids,
            )
            if not candidates:
                continue
            documents = [row["content"][:DOC_CHARS] for row in candidates]
            try:
                if args.backend == "llm":
                    picks = await asyncio.to_thread(
                        llm_rank, entry["name"], documents, args.top
                    )
                else:
                    picks = await asyncio.to_thread(
                        rerank, client, entry["name"], documents, args.top
                    )
            except Exception as exc:  # noqa: BLE001 —— 一条失败不该中断整轮
                skipped.append({"name": entry["name"], "error": f"{type(exc).__name__}: {exc}"[:160]})
                print(f"[skip] 重排失败，剔除该点 {entry['name']!r}: {exc}"[:200])
                continue
            if args.sleep:
                time.sleep(args.sleep)

            seen = [
                (uuid_text(candidates[i]["file_id"]), candidates[i]["content"]) for i in picks
            ]
            gold = entry["gold"]
            recall = {
                k: len([key for key in seen[:k] if key in gold]) / len(gold) for k in _env.K_LIST
            }
            hits = [pos for pos, key in enumerate(seen, start=1) if key in gold]
            gold_docs = {key[0] for key in gold}
            gold_pages = entry.get("gold_pages") or {}
            page_hit5 = 0
            for i in picks[:5]:
                row = candidates[i]
                pages = gold_pages.get(uuid_text(row["file_id"]))
                if pages and row["page_number"] is not None:
                    if any(abs(int(row["page_number"]) - p) <= 1 for p in pages):
                        page_hit5 = 1
                        break
            results.append(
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
                    "doc_hit5": int(any(key[0] in gold_docs for key in seen[:5])),
                    "doc_recall5": len({key[0] for key in seen[:5]} & gold_docs) / len(gold_docs),
                    "page_hit5": page_hit5,
                }
            )
            if index % 25 == 0:
                # 中途落盘：向量是按钱买的，跑一半崩了不该连缓存一起丢
                cache.save()
                print(
                    f"[run] {index}/{len(ordered_points)}  {time.time() - started:.0f}s  "
                    f"cache={len(cache.vectors)}",
                    flush=True,
                )

    cache.save()
    print(f"[cache] {cache.report()}")
    await close_db()

    summary = {
        "query_mode": "name",
        "scope": args.scope,
        "rerank": {"backend": args.backend, "depth": args.depth, "top": args.top},
        "excluded_documents": excluded,
        "chunks": n_chunks,
        "documents": len({item["doc"] for item in results}),
        "points": len(results),
        "skipped": skipped,
        "recall1": round(statistics.fmean(i["recall1"] for i in results), 4),
        "recall5": round(statistics.fmean(i["recall5"] for i in results), 4),
        "hit1": round(statistics.fmean(i["top1"] for i in results), 4),
        "hit5": round(statistics.fmean(i["hit5"] for i in results), 4),
        "mrr10": round(statistics.fmean(i["mrr10"] for i in results), 4),
        "doc_hit5": round(statistics.fmean(i["doc_hit5"] for i in results), 4),
        "page_hit5": round(statistics.fmean(i["page_hit5"] for i in results), 4),
        "recall5_ci95_cluster": [
            round(x, 4) for x in bootstrap_by_doc(results, "recall5", args.bootstrap)
        ],
        "hit5_ci95_cluster": [
            round(x, 4) for x in bootstrap_by_doc(results, "hit5", args.bootstrap)
        ],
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
    print(f"\n耗时 {time.time() - started:.0f}s，{len(results)} 个知识点")
    if skipped:
        print(f"[warn] {len(skipped)} 个知识点因重排失败被剔除，未计入指标")

    out = (
        Path(args.out)
        if args.out
        else _env.BACKEND / "data" / f"eval_recall_rerank_{args.scope}.json"
    )
    out.write_text(
        json.dumps({"summary": summary, "per_point": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[done] 明细写到 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
