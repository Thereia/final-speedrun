"""验证一个假设：知识点提炼时把英文原词一起存下来，能不能修掉「中文问英文材料」那块短板。

用法（cwd 必须是 backend）：

    .venv/Scripts/python.exe scripts/recall_eval/term_expand.py                # 生成术语 + 评测
    .venv/Scripts/python.exe scripts/recall_eval/term_expand.py --skip-generate # 复用已存术语

**为什么怀疑这里**：438 个知识点里有 112 个是「中文点名 + 英文材料」，那一桶
纯向量 0.152、纯 BM25 0.089、双路 0.188——是所有组合里最差的。根因不在检索，
在**提炼阶段丢信息**：课件原文是 `Bounded-Buffer Problem`，提炼出来的知识点只留了
「有界缓冲区」，英文原词被扔了，于是字面匹配彻底失效。

**验证分两步，第二步才是检索**：

1. 让模型给每个中文知识点补一个英文术语，先看这个术语**能不能在它的 gold 块里字面找到**。
   找不到就说明"补术语"这条路根本走不通，不用往下测检索。
2. 用「中文名 + 英文术语」当查询，跑 BM25 与双路，和现在的单语查询比。

术语生成按批做（一批 25 个），不逐条调用——300 多个点逐条跑既慢又没必要。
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
from evaluate import load_gold, resolve_scope  # noqa: E402
from hybrid_eval import BM25, rrf  # noqa: E402
from vectors import QueryVectorCache, search_with_cache  # noqa: E402

from sqlalchemy import text  # noqa: E402

from config import get_chat_client  # noqa: E402
from parsers.ingestion import FileIngestionService  # noqa: E402
from storage.database import close_db, get_session  # noqa: E402
from storage.dialect import uuid_param, uuid_text  # noqa: E402

CJK = re.compile(r"[\u4e00-\u9fff]")
TERMS_PATH = _env.BACKEND / "data" / "eval_terms.json"
BATCH = 25
PROMPT = """把下面这些中文计算机术语翻成课程里通用的英文标准术语（操作系统 / 编译原理课程）。
只输出 JSON 数组，不要解释，不要代码块：
[{{"zh": "原词", "en": "english term"}}]

术语：
{terms}"""


def extract_json(raw: str) -> list[dict]:
    match = re.search(r"\[.*\]", raw, re.DOTALL)
    if match is None:
        raise ValueError(f"没有 JSON 数组：{raw[:100]!r}")
    return json.loads(match.group(0))


def generate_terms(names: list[str]) -> dict[str, str]:
    client = get_chat_client()
    terms: dict[str, str] = {}
    for start in range(0, len(names), BATCH):
        chunk = names[start : start + BATCH]
        listing = "\n".join(f"- {name}" for name in chunk)
        try:
            raw = client.text(
                [{"role": "user", "content": PROMPT.format(terms=listing)}],
                temperature=0.0,
                max_tokens=1200,
                deadline_at=time.monotonic() + 120,
                stage="recall_eval_terms",
            )
            for item in extract_json(raw):
                zh = (item.get("zh") or "").strip()
                en = (item.get("en") or "").strip()
                if zh and en:
                    terms[zh] = en
        except Exception as exc:  # noqa: BLE001 —— 一批失败不该中断
            print(f"[warn] 第 {start // BATCH + 1} 批术语生成失败：{type(exc).__name__}: {exc}"[:160])
        print(f"[terms] {min(start + BATCH, len(names))}/{len(names)}", flush=True)
        time.sleep(0.3)
    return terms


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scope", default="teaching", choices=("teaching", "all"))
    parser.add_argument("--depth", type=int, default=50)
    parser.add_argument("--skip-generate", action="store_true")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    print(f"[chat] {_env.ensure_chat_backend('auto', 'glm-4-flash')}")
    manifest = json.loads((_env.BACKEND / "data" / "eval_manifest.json").read_text("utf-8"))
    notebook_id = manifest["notebook_id"]
    allowed, excluded = resolve_scope(manifest, args.scope)
    points, n_chunks = await load_gold(notebook_id, allowed)
    scope_ids = sorted(allowed) if allowed is not None else None
    print(f"[data] {n_chunks} 块 / {len(points)} 个知识点")

    chinese_names = sorted({entry["name"] for entry in points.values() if CJK.search(entry["name"])})
    print(f"[terms] 需要补英文的中文知识点：{len(chinese_names)} 个")

    if args.skip_generate and TERMS_PATH.exists():
        terms = json.loads(TERMS_PATH.read_text("utf-8"))
        print(f"[terms] 复用已存的 {len(terms)} 条")
    else:
        terms = generate_terms(chinese_names)
        TERMS_PATH.write_text(json.dumps(terms, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[terms] 生成 {len(terms)} 条，写到 {TERMS_PATH}")

    # 第一步：补出来的英文术语，能不能在 gold 块里字面找到
    found = 0
    tested = 0
    for entry in points.values():
        english = terms.get(entry["name"])
        if not english:
            continue
        tested += 1
        lowered = [content.lower() for _, content in entry["gold"]]
        if any(english.lower() in content for content in lowered):
            found += 1
    print(
        f"\n[核对] {tested} 个中文知识点里，补出的英文术语能在自己的 gold 块里字面找到："
        f"{found} 个（{found / max(1, tested) * 100:.0f}%）"
        f"—— 对照：中文名本身能字面找到的是 44%"
    )

    # 第二步：用「中文名 + 英文术语」当查询，重跑 BM25 与双路
    async with get_session() as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT c.file_id AS file_id, c.content AS content
                      FROM chunks c JOIN notebook_files nf ON nf.file_id = c.file_id
                     WHERE nf.notebook_id = :n AND nf.is_enabled
                    """
                ),
                {"n": uuid_param(notebook_id)},
            )
        ).mappings().all()
    corpus = [
        (uuid_text(row["file_id"]), row["content"])
        for row in rows
        if allowed is None or uuid_text(row["file_id"]) in allowed
    ]
    keys = list(corpus)
    bm25 = BM25([content for _, content in keys])

    service = FileIngestionService()
    cache = QueryVectorCache()
    per_point: list[dict] = []
    started = time.time()
    for number, (point_id, entry) in enumerate(sorted(points.items()), start=1):
        english = terms.get(entry["name"])
        query = f"{entry['name']} {english}" if english else entry["name"]
        gold = entry["gold"]
        name_cjk = bool(CJK.search(entry["name"]))
        gold_cjk = bool(CJK.search("".join(content for _, content in gold)))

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
        bm25_old = [keys[i] for i, _ in bm25.search(entry["name"], args.depth)]
        bm25_new = [keys[i] for i, _ in bm25.search(query, args.depth)]
        hybrid_old = rrf([vector_keys, bm25_old])
        hybrid_new = rrf([vector_keys, bm25_new])

        def hit5(ranked: list[str]) -> int:
            return int(any(key in gold for key in ranked[:5]))

        per_point.append(
            {
                "point_id": point_id,
                "doc": entry["doc"],
                "bucket": ("中文名" if name_cjk else "英文名")
                + "+"
                + ("中文材料" if gold_cjk else "英文材料"),
                "has_term": bool(english),
                "bm25_old": hit5(bm25_old),
                "bm25_new": hit5(bm25_new),
                "hybrid_old": hit5(hybrid_old),
                "hybrid_new": hit5(hybrid_new),
            }
        )
        if number % 100 == 0:
            print(f"[run] {number}/{len(points)}  {time.time() - started:.0f}s", flush=True)

    await close_db()

    def summarize(label: str, subset: list[dict]) -> float:
        return round(statistics.fmean(p[label] for p in subset), 4) if subset else float("nan")

    print(f"\n{'组合':<20}{'知识点':>7}{'BM25(原)':>10}{'BM25(加术语)':>13}{'双路(原)':>10}{'双路(加术语)':>13}")
    print("-" * 76)
    buckets: dict[str, list[dict]] = {}
    for row in per_point:
        buckets.setdefault(row["bucket"], []).append(row)
    for name, rows in sorted(buckets.items()):
        print(
            f"{name:<20}{len(rows):>7}{summarize('bm25_old', rows):>10.3f}"
            f"{summarize('bm25_new', rows):>13.3f}{summarize('hybrid_old', rows):>10.3f}"
            f"{summarize('hybrid_new', rows):>13.3f}"
        )
    print("-" * 76)
    print(
        f"{'全部':<20}{len(per_point):>7}{summarize('bm25_old', per_point):>10.3f}"
        f"{summarize('bm25_new', per_point):>13.3f}"
        f"{summarize('hybrid_old', per_point):>10.3f}{summarize('hybrid_new', per_point):>13.3f}"
    )

    improved = sum(1 for p in per_point if p["hybrid_new"] > p["hybrid_old"])
    worsened = sum(1 for p in per_point if p["hybrid_new"] < p["hybrid_old"])
    print(f"\n双路加术语后：{improved} 条变好，{worsened} 条变差")

    out = Path(args.out) if args.out else _env.BACKEND / "data" / "eval_recall_terms_teaching.json"
    out.write_text(
        json.dumps(
            {"terms_generated": len(terms), "term_in_gold": [found, tested], "per_point": per_point},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"[done] 明细写到 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
