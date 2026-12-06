"""对已经跑完的 result_<key>.json 重新打分（回答不动，只换评分）。

用途：评分表刻度变宽时，不必重跑生成——回答是冻结的，重打分即可。
用法：python scripts/persona_eval/rescore.py jia1 [jia2 ...]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dotenv import load_dotenv  # noqa: E402

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parents[1]
load_dotenv(BACKEND / ".env")
sys.path.insert(0, str(BACKEND))

from run_persona import ARMS, TARGET_QUESTIONS, score_client, score_one  # noqa: E402


def main() -> None:
    keys = sys.argv[1:] or [
        p.stem.removeprefix("result_") for p in HERE.glob("result_*.json")
    ]
    client = score_client()
    for key in keys:
        path = HERE / f"result_{key}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        if "answers" not in data:
            print(f"[{key}] 没有回答，跳过")
            continue
        direction = data["direction"]
        scores: dict = {}
        for q, arms in data["answers"].items():
            scores[q] = {}
            for arm in ARMS:
                scores[q][arm] = score_one(client, direction, arms[arm])
        data["scores"] = scores
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

        means = {}
        for arm in ARMS:
            vals = [scores[q][arm]["total"] for q in scores]
            means[arm] = round(sum(vals) / len(vals), 2)
        print(f"[{key}] {data['label']} 均值（30 分制）{means}")


if __name__ == "__main__":
    main()
