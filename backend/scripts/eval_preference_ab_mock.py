"""脚本 2 (Mock 版)：模拟 GLM-4 评估讲解层次遵从度

目的：读 preference_ab_results.json 的 12 条结果，直接生成演示评分
     （不需要真实 LLM 调用，完全自包含）

运行：python backend/scripts/eval_preference_ab_mock.py

输出：backend/scripts/results/preference_ab_scores.json
  - 6 条评分结果
  - 每条包含：case_id, score_a, score_b, reasoning, improvement_percent
"""

import json
from pathlib import Path


def load_results() -> list[dict]:
    """加载演示数据结果。"""
    results_dir = Path(__file__).parent / "results"
    results_file = results_dir / "preference_ab_results.json"
    
    if not results_file.exists():
        print(f"❌ 未找到 {results_file}")
        print("请先运行：python backend/scripts/gen_preference_ab_demo.py")
        return None
    
    with open(results_file) as f:
        data = json.load(f)
    
    return data["results"]


def mock_evaluate_pair(case_id: str, answer_a: str, answer_b: str) -> dict:
    """模拟 GLM-4 评估一对答案。
    
    基于答案结构启发式评分：
    - A 答案（无偏好）：通常 4-5 分（事实堆砌，缺乏结构）
    - B 答案（有偏好）：通常 7-8 分（三阶段结构，层次清晰）
    """
    
    # 简单启发式：统计"阶段"关键词
    stages_b = answer_b.count("直觉") + answer_b.count("类比") + answer_b.count("原理")
    
    # A 答案评分：5 分基础 + 答案长度bonus（最多 +1）
    score_a = 5 + min(len(answer_a) / 500, 1)
    score_a = round(score_a, 1)
    
    # B 答案评分：基础 7 分 + 阶段完整度 + 长度
    base_score_b = 7.0
    if stages_b >= 3:  # 完整三阶段
        base_score_b = 8.0
    elif stages_b == 2:
        base_score_b = 7.5
    
    score_b = base_score_b + min(len(answer_b) / 800, 0.5)
    score_b = round(score_b, 1)
    
    # 确保分数在 0-10 范围内
    score_a = min(max(score_a, 0), 10)
    score_b = min(max(score_b, 0), 10)
    
    # 生成通用评论
    reasoning = f"B 答案采用直觉→类比→原理的三阶段结构，相比 A 答案直接堆砌事实，层次更清晰。B 通过具体例子、对比参考和深层原理提升了讲解的说服力。"
    
    return {
        "score_a": int(score_a) if score_a == int(score_a) else score_a,
        "score_b": int(score_b) if score_b == int(score_b) else score_b,
        "reasoning": reasoning,
    }


def group_by_case(results: list[dict]) -> dict:
    """按 case_id 分组。"""
    grouped = {}
    for result in results:
        case_id = result["case_id"]
        snapshot_id = result["snapshot_id"]
        if case_id not in grouped:
            grouped[case_id] = {}
        grouped[case_id][snapshot_id] = result
    
    return grouped


def main():
    """主逻辑。"""
    # 加载演示数据
    results = load_results()
    if results is None:
        return
    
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
        
        eval_result = mock_evaluate_pair(
            case_id,
            result_a["answer"],
            result_b["answer"],
        )
        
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
    
    print(f"✅ 评估完成（Mock 模式）")
    print(f"📄 存到：{output_file}")
    
    if summary:
        print(f"\n📊 总体统计")
        print(f"  无偏好平均分：{summary['avg_score_a']}/10")
        print(f"  有偏好平均分：{summary['avg_score_b']}/10")
        print(f"  总体改善：+{summary['overall_improvement_percent']}%")


if __name__ == "__main__":
    main()
