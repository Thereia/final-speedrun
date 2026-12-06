"""把 16 份回答变成可比的数字：结构指标，不需要再调模型。

选这四个指标的理由：它们是两个人设偏好差异的**直接投影**，而且能自动数出来。

  首个公式位置 / 全文长度   甲要"先讲人话再公式" → 这个比例越高越贴合甲
  类比标记数量              甲吃比喻，乙反感比喻
  分步编号条数              乙要"第一步第二步"，甲不需要
  结论前置                  乙要"先给结论"，甲要"先说人话"

指标是机械的，有误判空间（比如"相当于"有时不是类比），所以另有一份
glm-4 的 0—10 分评分作交叉验证，见 score_rubric.py。
"""

from __future__ import annotations

import json
import re
import statistics
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARMS = ["当场版", "归来版", "空白版", "错配版"]

ANALOGY = ["就像", "好比", "相当于", "打个比方", "通俗地说", "通俗地说", "想象一下",
           "像是", "类似于", "像排队", "像个", "如同", "可以理解为"]
FORMULA = re.compile(r"[=＝]")
STEP = re.compile(r"(?:^|\n)\s*(?:\d+[\.、)]|\*\*\d)")
CONCLUSION = ["结论", "先说", "答案是", "总结"]


def first_formula_ratio(text: str) -> float | None:
    m = FORMULA.search(text)
    if not m:
        return None
    return round(m.start() / max(len(text), 1), 3)


def metrics(text: str) -> dict:
    head = text[:150]
    return {
        "chars": len(text),
        "formula_pos_ratio": first_formula_ratio(text),
        "analogy": sum(text.count(w) for w in ANALOGY),
        "steps": len(STEP.findall(text)),
        "conclusion_first": int(any(w in head for w in CONCLUSION)),
    }


def main() -> None:
    data = json.loads((HERE / "answers.json").read_text(encoding="utf-8"))
    rows: dict[tuple[str, str, str], dict] = {}
    for persona, payload in data.items():
        for q, arms in payload["answers"].items():
            for arm, text in arms.items():
                rows[(persona, q, arm)] = metrics(text)

    print(f"{'人设':4}{'问题':5}{'组':7}{'字数':>6}{'公式位置':>9}{'类比':>6}{'分步':>6}{'结论前置':>8}")
    for (persona, q, arm), m in sorted(rows.items()):
        pos = "-" if m["formula_pos_ratio"] is None else f"{m['formula_pos_ratio']:.3f}"
        print(f"{persona:6}{q:6}{arm:8}{m['chars']:>6}{pos:>10}{m['analogy']:>6}{m['steps']:>6}{m['conclusion_first']:>8}")

    print("\n===== 按人设分组求均值（每个组 2 个问题） =====")
    for persona in data:
        print(f"\n[{persona}]")
        for arm in ARMS:
            ms = [m for (p, q, a), m in rows.items() if p == persona and a == arm]
            if not ms:
                continue
            ratios = [m["formula_pos_ratio"] for m in ms if m["formula_pos_ratio"] is not None]
            print(
                f"  {arm:6} 字数 {statistics.mean(m['chars'] for m in ms):6.0f}"
                f"  公式位置 {statistics.mean(ratios) if ratios else float('nan'):.3f}"
                f"  类比 {statistics.mean(m['analogy'] for m in ms):5.1f}"
                f"  分步 {statistics.mean(m['steps'] for m in ms):5.1f}"
                f"  结论前置 {statistics.mean(m['conclusion_first'] for m in ms):.2f}"
            )

    (HERE / "metrics.json").write_text(
        json.dumps({f"{p}|{q}|{a}": m for (p, q, a), m in rows.items()},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
