"""量化「补搜有几条命」：把一次检索换成最多三次不同措辞的检索，看并集能到多少。

用法（cwd 必须是 backend）：

    .venv/Scripts/python.exe scripts/recall_eval/multi_attempt.py
    .venv/Scripts/python.exe scripts/recall_eval/multi_attempt.py --skip-generate

**为什么测这个**：`agent/nodes.py` 的补搜工具有 2 次机会（`MAX_EXTRA_SEARCHES = 2`），
模型可以「换一种说法」再检索一次，新片段会**追加**进证据列表（按内容去重）。
所以线上实际看到的是「1 次预检索 + 最多 2 次补搜」的**并集**，不是单次的 top-5。

**口径**：三次都用**当前的纯向量检索**（线上就是这个），每次 limit=5，
判「并集里有没有 gold」。这样量出来的差额就是补搜本身的价值——不含双路、不含重排。

**改写是模型生成的**：让 chat 模型把知识点改写成两种「学生会怎么问」的说法。
按批生成（一批 20 个），不逐条调用。生成的变体存到 `data/eval_query_variants.json`，
可以复跑。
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
from evaluate import load_gold, resolve_scope  # noqa: E402
from vectors import QueryVectorCache, search_with_cache  # noqa: E402

from config import get_chat_client  # noqa: E402
from parsers.ingestion import FileIngestionService  # noqa: E402
from storage.database import close_db  # noqa: E402
from storage.dialect import uuid_text  # noqa: E402

VARIANTS_PATH = _env.BACKEND / "data" / "eval_query_variants.json"
BATCH = 20
PROMPT = """把下面每个知识点改写成两种「学生会怎么问」的检索说法，用于在课件里找材料。
要求：保留关键技术术语；换掉说法和语序；不要用「什么是」这种空话套子。
只输出 JSON 数组，不要解释：
[{{"zh": "原词", "v1": "第一种说法", "v2": "第二种说法"}}]

知识点：
{items}"""


def parse_json(raw: str) -> list[dict]:
    match = re.search(r"\[.*\]", raw, re.DOTALL)
    if match is None:
        raise ValueError(f"没有 JSON 数组：{raw[:100]!r}")
    return json.loads(match.group(0))


def generate_variants(names: list[str]) -> dict[str, dict]:
    client = get_chat_client()
    out: dict[str, dict] = {}
    for start in range(0, len(names), BATCH):
        chunk = names[start : start + BATCH]
        listing = "\n".join(f"- {name}" for name in chunk)
        try:
            raw = client.text(
                [{"role": "user", "content": PROMPT.format(items=listing)}],
                temperature=0.7,
                max_tokens=1600,
                deadline_at=time.monotonic() + 120,
                stage="recall_eval_variants",
            )
            for item in parse_json(raw):
                zh = (item.get("zh") or "").strip()
                if zh:
                    out[zh] = {
                        "v1": (item.get("v1") or zh).strip() or zh,
                        "v2": (item.get("v2") or zh).strip() or zh,
                    }
        except Exception as exc:  # noqa: BLE001
            print(f"[warn] 第 {start // BATCH + 1} 批改写失败：{type(exc).__name__}: {exc}"[:150])
        print(f"[variants] {min(start + BATCH, len(names))}/{len(names)}", flush=True)
        time.sleep(0.3)
    return out


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scope", default="teaching", choices=("teaching", "all"))
    parser.add_argument("--limit", type=int, default=5, help="每次检索取几段（线上预检索是 5）")
    parser.add_argument("--skip-generate", action="store_true")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    print(f"[chat] {_env.ensure_chat_backend('auto', 'glm-4-flash')}")
    manifest = json.loads((_env.BACKEND / "data" / "eval_manifest.json").read_text("utf-8"))
    notebook_id = manifest["notebook_id"]
    allowed, _ = resolve_scope(manifest, args.scope)
    points, n_chunks = await load_gold(notebook_id, allowed)
    scope_ids = sorted(allowed) if allowed is not None else None
    print(f"[data] {n_chunks} 块 / {len(points)} 个知识点")

    names = sorted({entry["name"] for entry in points.values()})
    if args.skip_generate and VARIANTS_PATH.exists():
        variants = json.loads(VARIANTS_PATH.read_text("utf-8"))
        print(f"[variants] 复用已存的 {len(variants)} 条")
    else:
        variants = generate_variants(names)
        VARIANTS_PATH.write_text(
            json.dumps(variants, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"[variants] 生成 {len(variants)} 条，写到 {VARIANTS_PATH}")

    identical = sum(
        1
        for v in variants.values()
        if v["v1"] == v["v2"]
    )
    print(f"[variants] 两种说法完全相同的：{identical} 条（说明改写基本没变化）")

    service = FileIngestionService()
    cache = QueryVectorCache()
    per_point: list[dict] = []
    started = time.time()
    for number, (point_id, entry) in enumerate(sorted(points.items()), start=1):
        name = entry["name"]
        pair = variants.get(name) or {"v1": name, "v2": name}
        queries = [name, pair["v1"], pair["v2"]]
        gold = entry["gold"]

        sets: list[list[tuple[str, str]]] = []
        for query in queries:
            rows = await search_with_cache(
                service,
                cache,
                query=query,
                notebook_id=notebook_id,
                user_id=manifest["user_id"],
                limit=args.limit,
                file_ids=scope_ids,
            )
            sets.append([(uuid_text(r["file_id"]), r["content"]) for r in rows])

        def stats(keys: list[tuple[str, str]]) -> tuple[int, float]:
            hits = [k for k in keys if k in gold]
            return int(bool(hits)), (len(hits) / len(gold))

        stage1 = stats(sets[0])
        union2 = stats(list(dict.fromkeys(sets[0] + sets[1])))
        union3 = stats(list(dict.fromkeys(sets[0] + sets[1] + sets[2])))
        per_point.append(
            {
                "point_id": point_id,
                "doc": entry["doc"],
                "hit1": stage1[0],
                "recall1": stage1[1],
                "hit2": union2[0],
                "recall2": union2[1],
                "hit3": union3[0],
                "recall3": union3[1],
                "sizes": [len(s) for s in sets],
                "same_query": queries[1] == name and queries[2] == name,
            }
        )
        if number % 50 == 0:
            print(f"[run] {number}/{len(points)}  {time.time() - started:.0f}s", flush=True)

    await close_db()

    print()
    print(f"{'阶段':<28}{'Hit@5':>9}{'Recall@5':>10}")
    print("-" * 47)
    for label, key in (
        ("① 预检索（1 次）", "hit1"),
        ("② 预检索 + 补搜 1 次", "hit2"),
        ("③ 预检索 + 补搜 2 次", "hit3"),
    ):
        recall_key = key.replace("hit", "recall")
        print(
            f"{label:<28}{statistics.fmean(p[key] for p in per_point):>9.4f}"
            f"{statistics.fmean(p[recall_key] for p in per_point):>10.4f}"
        )

    improved2 = sum(1 for p in per_point if p["hit2"] > p["hit1"])
    improved3 = sum(1 for p in per_point if p["hit3"] > p["hit2"])
    worsened3 = sum(1 for p in per_point if p["hit3"] < p["hit2"])
    print(f"\n补搜 1 次救回：{improved2} 条")
    print(f"补搜 2 次再救回：{improved3} 条（变差 {worsened3} 条）")
    print(f"平均每次检索返回 {statistics.fmean(sum(p['sizes']) / 3 for p in per_point):.1f} 段")

    out = Path(args.out) if args.out else _env.BACKEND / "data" / "eval_recall_multiturn_teaching.json"
    out.write_text(
        json.dumps({"per_point": per_point}, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"[done] 明细写到 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
