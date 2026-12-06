"""汇总第二轮（6 人设 × 3 问题 × 4 组）的分数。

口径：每个(人设, 问题)格子是一个配对样本，同一格子里四组的回答面对的是同一个
问题、同一份课件，差别只有上下文条件。所以主指标是**配对差值**，不是组均值差：
它把"这道题本身难不难"消掉了。

用法：python scripts/persona_eval/aggregate_r2.py
"""

from __future__ import annotations

import json
import statistics
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARMS = ["当场版", "归来版", "空白版", "错配版"]
PAIRS = [("归来版", "空白版"), ("归来版", "错配版"), ("当场版", "归来版")]


def _stats(vals: list[float]) -> dict:
    if not vals:
        return {"n": 0}
    return {
        "n": len(vals),
        "mean": round(statistics.mean(vals), 2),
        "median": round(statistics.median(vals), 2),
        "min": round(min(vals), 2),
        "max": round(max(vals), 2),
        "sd": round(statistics.pstdev(vals), 2),
        "positive": sum(1 for v in vals if v > 0),
        "zero": sum(1 for v in vals if v == 0),
        "negative": sum(1 for v in vals if v < 0),
    }


def main() -> None:
    files = sorted(HERE.glob("result_*.json"))
    records = []
    for f in files:
        d = json.loads(f.read_text(encoding="utf-8"))
        if "scores" not in d:
            print(f"[跳过] {f.name}: {d.get('error')}")
            continue
        records.append(d)

    if not records:
        print("没有可汇总的结果")
        return

    print(f"人设 {len(records)} 个：{[r['label'] for r in records]}")
    cells = len(records) * len(next(iter(records[0]["scores"])))
    print(f"格子数（人设 × 问题）= {cells}\n")

    print("== 各组均分（30 分制） ==")
    for r in records:
        row = {}
        for arm in ARMS:
            vals = [r["scores"][q][arm]["total"] for q in r["scores"]]
            row[arm] = round(statistics.mean(vals), 2)
        print(f"  {r['label']:4}({r['direction']:9}) {row}")

    print("\n== 按方向合并 ==")
    for direction in ("intuition", "terse"):
        sub = [r for r in records if r["direction"] == direction]
        if not sub:
            continue
        row = {}
        for arm in ARMS:
            vals = [x["scores"][q][arm]["total"] for x in sub for q in x["scores"]]
            row[arm] = round(statistics.mean(vals), 2)
        print(f"  {direction:9} n={len(sub)} 人设 / {len(sub) * 3} 格  {row}")

    print("\n== 配对差值（同一格内相减，消掉题目难度） ==")
    for x_label, y_label in PAIRS:
        diffs = []
        for r in records:
            for q in r["scores"]:
                diffs.append(
                    r["scores"][q][x_label]["total"] - r["scores"][q][y_label]["total"]
                )
        s = _stats(diffs)
        print(
            f"  {x_label} − {y_label}: 均值 {s['mean']:+.2f}  中位 {s['median']:+.2f}"
            f"  区间 [{s['min']:+.0f}, {s['max']:+.0f}]  SD {s['sd']:.2f}"
            f"  正/零/负 = {s['positive']}/{s['zero']}/{s['negative']} (n={s['n']})"
        )

    print("\n== 分维度（归来 − 空白，均按 10 分制） ==")
    for direction in ("intuition", "terse"):
        sub = [r for r in records if r["direction"] == direction]
        if not sub:
            continue
        keys = [k for k in sub[0]["scores"]["q1"]["归来版"] if k != "total"]
        print(f"  [{direction}]")
        for k in keys:
            a = statistics.mean(x["scores"][q]["归来版"][k] for x in sub for q in x["scores"])
            b = statistics.mean(x["scores"][q]["空白版"][k] for x in sub for q in x["scores"])
            c = statistics.mean(x["scores"][q]["错配版"][k] for x in sub for q in x["scores"])
            print(f"    {k:10} 归来 {a:5.2f} | 空白 {b:5.2f} | 错配 {c:5.2f}  → {a - b:+.2f}")

    out = {
        "personas": [
            {
                "key": r["key"],
                "label": r["label"],
                "direction": r["direction"],
                "doc": r["doc"],
                "scores": r["scores"],
            }
            for r in records
        ]
    }
    (HERE / "aggregate_r2.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("\nsaved: aggregate_r2.json")


if __name__ == "__main__":
    main()
