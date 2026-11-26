"""脚本 2：用 GLM-4 评估讲解层次遵从度

目的：读 preference_ab_results.json 的 12 条结果，按 case_id 分组（6 对），
     对每对调用 GLM-4 评估，计算改善百分比

运行：python backend/scripts/eval_preference_ab.py

需要：ZHIPU_API_KEY 在环境变量或 backend/.env 中

输出：backend/scripts/results/preference_ab_scores.json
  - 6 条评分结果
  - 每条包含：case_id, score_a, score_b, reasoning, improvement_percent
"""

import json
import os
import sys
import time
from pathlib import Path
from collections import defaultdict

# 加载 .env
from dotenv import load_dotenv
env_file = Path(__file__).parent.parent / ".env"
if env_file.exists():
    load_dotenv(env_file)

sys.path.insert(0, str(Path(__file__).parent.parent))

# 脚本与业务代码走同一个出口（config 的工厂 + llm.policy 的边界）：
# 「一次性脚本」在这个仓库里会变成永久文件，白名单里留一条裸 SDK 调用，
# 封口方案就多一个挡不住的洞（docs/spec-r15-unified-model-calls.md §3 c4）。
from config import create_zhipu_client  # noqa: E402
from llm.policy import call_with_policy  # noqa: E402

# 一次评分调用的预算（秒）：只回一段不长的 JSON，120s 已经是很宽的余量
SCORE_BUDGET_S = 120.0


def load_results() -> list[dict]:
    """加载演示数据结果。"""
    results_dir = Path(__file__).parent / "results"
    results_file = results_dir / "preference_ab_results.json"
    
    if not results_file.exists():
        print(f"❌ 未找到 {results_file}")
        print("请先运行：python backend/scripts/gen_preference_ab_demo.py")
        sys.exit(1)
    
    with open(results_file) as f:
        data = json.load(f)
    
    return data["results"]


def group_by_case(results: list[dict]) -> dict[str, dict]:
    """按 case_id 分组，返回 {case_id: {A: result, B: result}}。"""
    grouped = defaultdict(dict)
    for result in results:
        case_id = result["case_id"]
        snapshot_id = result["snapshot_id"]
        grouped[case_id][snapshot_id] = result
    
    return dict(grouped)


def evaluate_pair(client, case_id: str, answer_a: str, answer_b: str, question: str) -> dict:
    """调用 GLM-4 评估一对答案。"""
    
    prompt = f"""你是讲解质量评估专家。请按以下标准评分：

## 评分标准

讲解层次遵从度（满分 10 分）：
- 直觉阶段（0-3 分）：用简单例子说"是什么"，直接易懂
- 类比阶段（0-3 分）：与已知概念比较，增进理解
- 原理阶段（0-4 分）：深入解释"为什么这样"，满足好奇心

## 评估任务

问题：{question}

**回答 A**（无偏好讲解）：
{answer_a}

**回答 B**（有偏好讲解）：
{answer_b}

请评分，返回 JSON 格式：
{{
  "score_a": <0-10整数>,
  "score_b": <0-10整数>,
  "reasoning": "对比分析"
}}

**注意**：只返回 JSON，不要其他文字。
"""
    
    deadline_at = time.monotonic() + SCORE_BUDGET_S

    def attempt():
        return client.chat.completions.create(
            model="glm-4",
            messages=[{
                "role": "user",
                "content": prompt,
            }],
            response_format={"type": "json_object"},
            # 与预算对齐的单次请求上限：卡在 socket 读上的那一次也有上界
            timeout=max(1.0, deadline_at - time.monotonic()),
        )

    try:
        response = call_with_policy(
            attempt, deadline_at=deadline_at, stage="prefs_ab_eval"
        )
        
        result_text = response.choices[0].message.content
        result = json.loads(result_text)
        
        return result
    except json.JSONDecodeError as e:
        print(f"⚠️  JSON 解析失败：{result_text[:100]}")
        return None
    except Exception as e:
        print(f"❌ GLM-4 调用失败：{e}")
        return None


def main():
    """主逻辑。"""
    api_key = os.getenv("ZHIPU_API_KEY")
    if not api_key:
        print("❌ 未设置 ZHIPU_API_KEY 环境变量")
        print("请在 backend/.env 中添加：ZHIPU_API_KEY=your_key")
        sys.exit(1)
    
    client = create_zhipu_client()
    
    # 加载演示数据
    results = load_results()
    grouped = group_by_case(results)
    
    print(f"📊 加载 {len(grouped)} 个用例，共 {len(results)} 条结果\n")
    
    # 评估每一对
    scores = []
    for case_id in sorted(grouped.keys()):
        pair = grouped[case_id]
        
        if "A" not in pair or "B" not in pair:
            print(f"⚠️  {case_id} 缺少 A 或 B 快照")
            continue
        
        result_a = pair["A"]
        result_b = pair["B"]
        
        print(f"🔍 {case_id}：评估中...")
        
        eval_result = evaluate_pair(
            client,
            case_id,
            result_a["answer"],
            result_b["answer"],
            result_a["question"],
        )
        
        if eval_result is None:
            print(f"⚠️  {case_id} 评估失败，跳过")
            continue
        
        score_a = eval_result.get("score_a", 0)
        score_b = eval_result.get("score_b", 0)
        improvement = round((score_b - score_a) / max(score_a, 1) * 100, 1)
        
        score_record = {
            "case_id": case_id,
            "question": result_a["question"],
            "score_a": score_a,
            "score_b": score_b,
            "improvement_percent": improvement,
            "reasoning": eval_result.get("reasoning", ""),
        }
        scores.append(score_record)
        
        print(f"  ✓ A: {score_a}/10, B: {score_b}/10, 改善: +{improvement}%\n")
    
    # 计算总体改善
    if scores:
        avg_a = sum(s["score_a"] for s in scores) / len(scores)
        avg_b = sum(s["score_b"] for s in scores) / len(scores)
        overall_improvement = round((avg_b - avg_a) / max(avg_a, 1) * 100, 1)
        
        summary = {
            "total_cases": len(scores),
            "avg_score_a": round(avg_a, 2),
            "avg_score_b": round(avg_b, 2),
            "overall_improvement_percent": overall_improvement,
        }
    else:
        summary = {}
    
    # 保存
    results_dir = Path(__file__).parent / "results"
    output_file = results_dir / "preference_ab_scores.json"
    
    with open(output_file, "w", encoding="utf-8") as f:
        json.dump({
            "summary": summary,
            "scores": scores,
        }, f, ensure_ascii=False, indent=2)
    
    print(f"✅ 评估完成")
    print(f"📄 存到：{output_file}")
    
    if summary:
        print(f"\n📊 总体统计")
        print(f"  无偏好平均分：{summary['avg_score_a']}/10")
        print(f"  有偏好平均分：{summary['avg_score_b']}/10")
        print(f"  总体改善：+{summary['overall_improvement_percent']}%")


if __name__ == "__main__":
    main()
