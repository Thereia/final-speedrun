"""RECALL EVAL 步骤 3：把两次评测的明细做配对比较，判断「改动到底有没有用」。

用法（cwd 必须是 backend）：

    .venv/Scripts/python.exe scripts/recall_eval/compare.py \
        data/eval_recall_name_teaching.json data/eval_recall_name_all.json

**为什么必须配对，不能直接比两个均值**：

两次评测用的是同一批知识点，同一道题在 A 里中对在 B 里错是高度相关的。把两组
均值当独立样本比，方差里混进了「题目难度」这一大块，任何 5 个点以内的改动都会被
噪声吃掉。配对之后只看**不一致的那些题**（A 中 B 不中 / B 中 A 不中），
方差小一个量级。

**区间仍然按文档聚类**：不一致的题也会按文档成串出现（一份文件的切法变了，
它的题一起变），所以回答要重采样文档，不是重采样题。

**McNemar** 给的是「不一致的两边是否对称」的显著性，只对 0/1 指标（Hit@5）
成立；Recall@5 是连续值，只看配对差值的区间是否跨 0。

退出码：配对差值的区间跨 0 时返回 1（便于脚本里当门禁用）。
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _env  # noqa: E402,F401


def load(path: Path) -> dict[str, dict]:
    data = json.loads(path.read_text("utf-8"))
    return {item["point_id"]: item for item in data["per_point"]}


def mcnemar_exact(only_a: int, only_b: int) -> float:
    """McNemar 精确检验（双侧）。只在不一致的对子足够多时才有意义。"""
    n = only_a + only_b
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, k) for k in range(0, min(only_a, only_b) + 1))
    return min(1.0, 2 * tail / (2**n))


def paired_cluster_bootstrap(
    pairs: list[tuple[str, float, float]], rounds: int, seed: int = 20261203
) -> tuple[float, float]:
    """按文档整簇重采样，返回差值 (mean(新) - mean(旧)) 的 95% 区间。

    符号方向要和打印的「差值」列一致（candidate - baseline），否则区间和下界
    会看起来自相矛盾：差值为正，区间却是负的。
    """
    by_doc: dict[str, list[tuple[float, float]]] = {}
    for doc, a, b in pairs:
        by_doc.setdefault(doc, []).append((a, b))
    docs = sorted(by_doc)
    rng = random.Random(seed)
    deltas = []
    for _ in range(rounds):
        sample = [rng.choice(docs) for _ in docs]
        rows = [row for doc in sample for row in by_doc[doc]]
        if rows:
            deltas.append(
                statistics.fmean(b for _, b in rows) - statistics.fmean(a for a, _ in rows)
            )
    deltas.sort()
    if not deltas:
        return (float("nan"), float("nan"))
    lo = deltas[int(round(0.025 * (len(deltas) - 1)))]
    hi = deltas[int(round(0.975 * (len(deltas) - 1)))]
    return (lo, hi)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("baseline", help="基线明细 JSON（旧配置）")
    parser.add_argument("candidate", help="新配置明细 JSON")
    parser.add_argument("--label-baseline", default="基线")
    parser.add_argument("--label-candidate", default="新配置")
    parser.add_argument("--bootstrap", type=int, default=4000)
    args = parser.parse_args()

    base = load(Path(args.baseline))
    cand = load(Path(args.candidate))
    shared = sorted(set(base) & set(cand))
    if not shared:
        raise SystemExit("两份明细没有共同的知识点，无法配对（是不是换了语料？）")

    dropped = len(set(base) - set(cand))
    added = len(set(cand) - set(base))
    if dropped or added:
        print(
            f"[warn] 只比对共同知识点：{len(shared)} 个共同 / "
            f"基线独有 {dropped} / 新配置独有 {added}（这部分不参与比较）"
        )

    print()
    print(f"{'指标':<14}{args.label_baseline:>10}{args.label_candidate:>10}{'差值':>10}  {'95% 区间(按文档聚类)':>22}")
    print("-" * 78)

    recall5_interval: tuple[float, float] = (float("nan"), float("nan"))
    for key in ("hit5", "recall5", "doc_hit5", "page_hit5"):
        pairs = [(base[pid]["doc"], float(base[pid][key]), float(cand[pid][key])) for pid in shared]
        mean_a = statistics.fmean(a for _, a, _ in pairs)
        mean_b = statistics.fmean(b for _, _, b in pairs)
        lo, hi = paired_cluster_bootstrap(pairs, args.bootstrap)
        if key == "recall5":
            recall5_interval = (lo, hi)
        crosses_zero = lo <= 0 <= hi
        print(
            f"{key:<14}{mean_a:>10.4f}{mean_b:>10.4f}{mean_b - mean_a:>+10.4f}"
            f"  [{lo:+.4f}, {hi:+.4f}]"
            + ("" if not crosses_zero else "  ← 跨 0")
        )

    only_base = sum(1 for pid in shared if base[pid]["hit5"] and not cand[pid]["hit5"])
    only_cand = sum(1 for pid in shared if cand[pid]["hit5"] and not base[pid]["hit5"])
    discordant = only_base + only_cand
    p_value = mcnemar_exact(only_base, only_cand)
    print()
    print(
        f"Hit@5 不一致对：基线中/新配置不中 {only_base}，新配置中/基线不中 {only_cand}，"
        f"共 {discordant}"
    )
    print(f"McNemar 精确检验 p = {p_value:.4f}" + ("" if p_value < 0.05 else "（不显著）"))
    if discordant < 20:
        print("[warn] 不一致对少于 20，这次比较基本说明不了问题（改动太小或样本太少）")

    # 判定要同时满足两条：主指标的配对区间不跨 0，且不一致对子够多。
    # 只看区间不看对子数会出这种事：3 道题里翻了对，区间照样可能不跨 0，
    # 但那不是「改动有效」，是样本太少。
    interval_clean = not (recall5_interval[0] <= 0 <= recall5_interval[1])
    significant = interval_clean and discordant >= 20
    print()
    if significant:
        print(f"结论：Recall@5 配对区间 {recall5_interval} 不跨 0，且不一致对 {discordant} 条，改动可判定")
    elif interval_clean:
        print(f"结论：还判不了——不一致对只有 {discordant} 条（需 ≥20），区间干净也可能只是巧合")
    else:
        print(f"结论：还判不了——Recall@5 配对区间 {recall5_interval} 跨 0")
    return 0 if significant else 1


if __name__ == "__main__":
    raise SystemExit(main())
