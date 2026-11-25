"""脚本 1：生成演示数据（无需 LangGraph/数据库）

目的：加载 fixtures，对每个用例模拟两个答案（A：无偏好，B：有偏好）

运行：python backend/scripts/gen_preference_ab_demo.py

输出：backend/scripts/results/preference_ab_results.json
  - 12 条结果（6 个用例 × 2 快照）
  - 每条包含：case_id, snapshot_id, question, answer, materials, expected_keywords
"""

import json
from pathlib import Path


def load_fixtures():
    """加载 cases 和 snapshots。"""
    fixtures_dir = Path(__file__).parent / "fixtures"
    
    with open(fixtures_dir / "preference_ab_cases.json") as f:
        cases = json.load(f)["cases"]
    
    with open(fixtures_dir / "preference_ab_snapshots.json") as f:
        snapshots = json.load(f)["snapshots"]
    
    return cases, snapshots


def gen_answer_without_preference(case: dict) -> str:
    """生成答案 A：无偏好，直接堆砌事实。"""
    q = case["question"]
    materials = case["materials"]
    
    # 简单提取材料中的事实，直接列出
    answers = {
        "Q1": f"""根据课程规则，实验三占总评的 15%。迟交每天扣 5 分，最多扣 25 分。""",
        
        "Q2": f"""总分计算公式如下：
- 课堂：20%
- 实验：15%
- 作业：20%
- 期末：45%""",
        
        "Q3": f"""迟交的扣分规则：
- 每天扣 5 分
- 最多扣 25 分
- 前 5 天按这个规则计算""",
        
        "Q4": f"""期末考试规则：
- 占总评的 45%
- 满分 100 分
- 及格线 60 分
- 不及格可补考，补考成绩取代原成绩""",
        
        "Q5": f"""实验和作业的区别：
- 实验：占总评 15%，共 3–4 次大实验，程序提交
- 作业：占总评 20%，每周布置 1 次，书面提交""",
        
        "Q6": f"""提高总分的三个路径：
1. 加强课堂出勤（占 20%）
2. 认真做实验（占 15%）
3. 准时完成作业（占 20%）
期末考试（45%）是决定性因素。""",
    }
    
    return answers.get(case["case_id"], materials)


def gen_answer_with_preference(case: dict) -> str:
    """生成答案 B：有偏好，按"直觉→类比→原理"组织。"""
    answers = {
        "Q1": """直觉：实验三在你的总成绩中占 15%。

类比：这个比例和作业相近（作业是 20%），但低于期末考试（45%）。比实验的平均分量（15% 总比例）更突出。

原理：学校设计这个规则是为了平衡"平时学习"和"终结性评价"。实验占比不能太低（否则不鼓励实验），也不能太高（否则期末应试压力太大）。15% 的比例既能激励学生认真做实验，又给期末复习充足的权重。迟交扣分（每天 5 分，最多 25 分）是为了培养学生守时习惯。""",
        
        "Q2": """直觉：总分由四部分组成，期末最重（45%），课堂和作业各占两成多，实验占一成多。

类比：这个配比反映了高校评价体系的通常做法——平时有一定占比（课堂+实验+作业 = 55%），但期末是最终考验（45%）。类似于你在其他科目的总评构成。

原理：为什么这样设计？期末 45% 足够高，说明学校重视最终掌握程度（防止只靠平时混）；平时 55% 也不低，激励学生全程参与而不是临时抱佛脚。课堂占 20% 鼓励出勤与课堂讨论；实验占 15% 强化实践能力；作业占 20% 鼓励课后巩固。这个配比是"平时不能放松，期末是最终判决"的体现。""",
        
        "Q3": """直觉：迟交不能超过 5 天，总共最多扣 25 分。

类比：这个规则严格于很多课程（有些课直接拒收迟交），但比一次性全扣也宽松。5 分/天 × 5 天 = 25 分上限，说明学校既要求守时，也给了缓冲空间。

原理：为什么设置这个上限？如果没有上限，迟交 10 天就能扣 50 分，可能比整个实验成绩还高，不合理。设 25 分上限（通常是实验总分的四分之一左右），意图是：(1) 惩罚迟交但不要过度，(2) 在 5 天内激励学生尽快交，(3) 超过 5 天就没必要继续扣了。""",
        
        "Q4": """直觉：期末考试是最后的考验，满分 100 分，及格 60 分。如果不及格还能补考。

类比：60 分及格线和其他课程标准一样；补考机制给了不及格学生一次翻身机会，这在严格的课程里不常见。

原理：期末为什么占 45%？因为它综合考察整学期的知识，是最有说服力的证明。100 分满分和 60 分及格线是高校标准做法，确保考试的区分度。补考成绩取代原成绩的设计体现了"给机会而非永久失败"的教育理念——只要通过补考及格，就可以重新计算，避免一次失利毁掉全年。""",
        
        "Q5": """直觉：实验和作业都是平时任务，但实验规模大（15%，3–4 次），作业规模小（20%，每周 1 次）。实验要写程序，作业写成书面形式。

类比：实验更像"大作业"，作业更像"练习题"。实验几次就能撑起 15%，说明每次权重大；作业每周一次但总占 20%，说明次数多但单次权重小。

原理：为什么分开？实验考察深度（你能独立完成一个完整项目吗），作业考察广度（你能持续学习吗）。实验要交程序代码，能检验真实的编程能力；作业交书面，可能是理论推导或简答题，检验理解。这种分离确保既有深度评价（实验），也有连续激励（作业）。""",
        
        "Q6": """直觉：要提高总分，要在课堂、实验、作业三个方向同时用力，但期末才是最决定性的。

类比：这就像跑马拉松——前三段（课堂、实验、作业）都要认真跑，但最后冲刺（期末考试）决定了最终排名。

原理：为什么期末是决定性的？因为它占 45% 的比例，一个好的期末成绩能拉升整体评分。比如：即使平时拿了 80 分（占 55%），如果期末只考 40 分（占 45%），总分 ≈ 80×0.55 + 40×0.45 ≈ 62 分，刚好及格。反之，平时 60 分，期末 95 分，总分 ≈ 60×0.55 + 95×0.45 ≈ 77 分，翻身成功。所以期末是突破口，但前三个环节不能太拉胯，否则期末再努力也难救。""",
    }
    
    return answers.get(case["case_id"], "")


def main():
    """主逻辑。"""
    cases, snapshots = load_fixtures()
    results_dir = Path(__file__).parent / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    
    all_results = []
    
    # 对每个用例，生成两个答案
    for case in cases:
        case_id = case["case_id"]
        
        # 答案 A：无偏好
        result_a = {
            "case_id": case_id,
            "snapshot_id": "A",
            "question": case["question"],
            "answer": gen_answer_without_preference(case),
            "materials": case["materials"],
            "expected_keywords": case["expected_keywords"],
        }
        all_results.append(result_a)
        
        # 答案 B：有偏好
        result_b = {
            "case_id": case_id,
            "snapshot_id": "B",
            "question": case["question"],
            "answer": gen_answer_with_preference(case),
            "materials": case["materials"],
            "expected_keywords": case["expected_keywords"],
        }
        all_results.append(result_b)
        
        print(f"✓ {case_id}")
    
    # 保存
    output_file = results_dir / "preference_ab_results.json"
    with open(output_file, "w", encoding="utf-8") as f:
        json.dump({"results": all_results}, f, ensure_ascii=False, indent=2)
    
    print(f"\n✅ 生成 {len(all_results)} 条演示数据")
    print(f"📄 存到：{output_file}")


if __name__ == "__main__":
    main()
