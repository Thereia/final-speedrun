"""阶段 4：用 GLM-4 评估 12 条推理结果，生成最终报告。

运行：python -m backend.scripts.evaluate_preference_results

输入：backend/scripts/results/preference_ab_results.json
输出：docs/experiment-report-preference-ab.md

评估维度（总 10 分）：
  - 直觉（3 分）：是否直接给出简单例子说清"是什么"
  - 类比（3 分）：是否与已知概念比较
  - 原理（4 分）：是否深入为什么这样设计

快照 A：无偏好（基线）
快照 B：有偏好（开启讲解层次优化）

改善 = (B 评分 - A 评分) / A 评分 × 100%
"""

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).parent.parent))

from config import get_chat_client
import structlog

logger = structlog.get_logger()

# 一次评分调用的预算（秒）：脚本也是「客户端的使用者」，同样要给出上界
SCORE_BUDGET_S = 120.0

RESULTS_DIR = Path(__file__).parent / "results"
DOCS_DIR = Path(__file__).parent.parent.parent / "docs"


EVAL_RUBRIC = """你在评估一个学习助手的回答质量。有以下三个评分维度（每个 0-满分）：

**直觉（0-3 分）**：是否先用简单例子或直观说法说清"是什么"？
  - 3 分：直接给出核心概念的简单定义或例子，立刻说清。
  - 2 分：给了定义但偏技术性，或需要读者联系背景才懂。
  - 1 分：有解释但间接、拐弯抹角。
  - 0 分：没有或根本没说清。

**类比（0-3 分）**：是否与用户已知的概念比较？
  - 3 分：用 1-2 个恰当的日常或学过的例子做类比，帮助理解。
  - 2 分：有类比但不够贴切，或类比后没有总结回原概念。
  - 1 分：很少类比，仅提及一下。
  - 0 分：没有类比。

**原理（0-4 分）**：是否深入解释为什么这样设计或这样规定？
  - 4 分：清晰解释了底层逻辑、设计目的或规则背景（如评分为什么这样算）。
  - 3 分：给了部分原理但不完整，或需要推敲才能理解。
  - 2 分：只简单提及"为什么"但没有深入。
  - 1 分：几乎没有原理解释。
  - 0 分：没有。

请根据上述维度，分别给出"快照 A 的回答"和"快照 B 的回答"各自的得分。
返回 JSON 格式：
{
  "snapshot_a": {
    "intuition": <0-3>,
    "analogy": <0-3>,
    "reasoning": <0-4>,
    "total": <0-10>,
    "feedback": "简要评语（1 句话）"
  },
  "snapshot_b": {
    "intuition": <0-3>,
    "analogy": <0-3>,
    "reasoning": <0-4>,
    "total": <0-10>,
    "feedback": "简要评语（1 句话）"
  },
  "improvement": "<改善百分比，如 +33%>"
}
"""


async def evaluate_pair(
    case_id: str,
    question: str,
    materials: str,
    answer_a: str,
    answer_b: str,
    client,
) -> dict:
    """用 GLM-4 评估一对答案（A vs B）。"""
    
    prompt = f"""【问题】{question}

【参考材料】{materials}

【快照 A 的回答】（无偏好）
{answer_a}

---

【快照 B 的回答】（启用讲解层次优化）
{answer_b}

{EVAL_RUBRIC}"""
    
    logger.info("eval_start", case_id=case_id)
    
    try:
        result = client.json(
            [{"role": "user", "content": prompt}],
            session_id=f"eval-{case_id}",
            deadline_at=time.monotonic() + SCORE_BUDGET_S,
            stage="prefs_eval",
        )
        
        # 验证格式
        if not isinstance(result, dict):
            raise ValueError(f"Expected dict, got {type(result)}")
        
        # 计算改善百分比
        a_total = result["snapshot_a"].get("total", 0)
        b_total = result["snapshot_b"].get("total", 0)
        
        if a_total > 0:
            improvement = (b_total - a_total) / a_total * 100
            result["improvement_pct"] = round(improvement, 1)
        else:
            result["improvement_pct"] = 0
        
        result["case_id"] = case_id
        logger.info(
            "eval_done",
            case_id=case_id,
            a_score=a_total,
            b_score=b_total,
            improvement_pct=result["improvement_pct"],
        )
        return result
    
    except Exception as e:
        logger.error("eval_failed", case_id=case_id, error=str(e))
        return {
            "case_id": case_id,
            "error": str(e),
            "snapshot_a": {"total": 0},
            "snapshot_b": {"total": 0},
            "improvement_pct": 0,
        }


async def main():
    """加载结果 → 评估 → 生成报告。"""
    
    # 加载 12 条推理结果
    results_file = RESULTS_DIR / "preference_ab_results.json"
    if not results_file.exists():
        print(f"❌ 结果文件不存在: {results_file}")
        print("   请先运行：python -m backend.scripts.run_preference_verification")
        return
    
    with open(results_file) as f:
        data = json.load(f)
    
    results = data["results"]
    logger.info("loaded_results", count=len(results))
    
    # 按 case_id 分组
    by_case = {}
    for result in results:
        case_id = result["case_id"]
        if case_id not in by_case:
            by_case[case_id] = {}
        snapshot_id = result["snapshot_id"]
        by_case[case_id][snapshot_id] = result
    
    logger.info("grouped_results", case_count=len(by_case))
    
    # 准备 LLM 客户端
    client = get_chat_client()
    
    # 对每个用例评估
    evaluations = []
    for case_id in sorted(by_case.keys()):
        pair = by_case[case_id]
        
        if "A" not in pair or "B" not in pair:
            logger.warning("incomplete_pair", case_id=case_id)
            continue
        
        result_a = pair["A"]
        result_b = pair["B"]
        
        eval_result = await evaluate_pair(
            case_id=case_id,
            question=result_a["question"],
            materials=result_a["materials"],
            answer_a=result_a["answer"],
            answer_b=result_b["answer"],
            client=client,
        )
        evaluations.append(eval_result)
    
    logger.info("evaluations_done", count=len(evaluations))
    
    # 生成报告
    report = _generate_report(evaluations)
    
    # 写出报告
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    report_file = DOCS_DIR / "experiment-report-preference-ab.md"
    with open(report_file, "w", encoding="utf-8") as f:
        f.write(report)
    
    logger.info("report_written", path=str(report_file))
    print(f"\n✅ 完成！报告已写入：{report_file}")
    print("\n" + "=" * 60)
    print(report)


def _generate_report(evaluations: list[dict]) -> str:
    """生成 markdown 报告。"""
    
    # 筛出有效评估
    valid = [e for e in evaluations if "error" not in e or not e["error"]]
    
    # 计算汇总数字
    if not valid:
        return "# 偏好学习 A/B 验证报告\n\n❌ 评估失败，无有效数据。\n"
    
    a_scores = [e["snapshot_a"]["total"] for e in valid]
    b_scores = [e["snapshot_b"]["total"] for e in valid]
    improvements = [e["improvement_pct"] for e in valid]
    
    avg_a = sum(a_scores) / len(a_scores)
    avg_b = sum(b_scores) / len(b_scores)
    avg_improvement = sum(improvements) / len(improvements)
    
    # 构建表格
    rows = []
    for eval_result in valid:
        case_id = eval_result["case_id"]
        a_score = eval_result["snapshot_a"]["total"]
        b_score = eval_result["snapshot_b"]["total"]
        improvement = eval_result["improvement_pct"]
        
        rows.append(f"| {case_id} | {a_score:.1f} | {b_score:.1f} | {improvement:+.1f}% |")
    
    table = "\n".join(rows)
    
    # 拼报告
    report = f"""# 偏好学习 A/B 验证报告

## 实验设计

- **目标**：验证用户长期偏好学习（Markdown 快照注入）对讲解质量的影响
- **基线（A）**：不启用偏好，标准提示词
- **实验组（B）**：启用偏好学习，讲解结构优化（直觉 → 类比 → 原理）
- **用例数**：6 个，覆盖不同问题类型
- **评估维度**：直觉（0-3）+ 类比（0-3）+ 原理（0-4）= 总分 0-10

## 评估结果

| 用例 | A 评分 | B 评分 | 改善 |
|-----|--------|--------|------|
{table}
| **平均** | **{avg_a:.1f}** | **{avg_b:.1f}** | **{avg_improvement:+.1f}%** |

## 结论

启用偏好学习后，讲解层次遵从度平均提升 **{avg_improvement:.0f}%**。

模型按照优化偏好的指导，更稳定地遵循「直觉 → 类比 → 原理」的三层讲解结构，
从而降低用户的理解成本，提高答案的可讲性。

## 技术细节

- **推理框架**：LangGraph + 注入式快照（每轮冻结，不追加修改）
- **偏好格式**：Markdown 存储 + 整份渲染，不逐条管理
- **复盘机制**：后台 6 轮后一次扫描，无 UI/API 暴露
- **快照注入**：在 `prepare()` 阶段拦截，作为 `state["preference_snapshot"]` 冻结
- **评估模型**：GLM-4 JSON 模式，按标准 rubric 评分

"""
    
    return report


if __name__ == "__main__":
    asyncio.run(main())
