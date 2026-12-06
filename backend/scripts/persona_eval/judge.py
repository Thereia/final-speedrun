"""盲评：两份回答，问 glm-4 哪一份更贴合这位用户的偏好。

盲的点：提示里只有"回答 A / 回答 B"，没有组名、没有轮次、没有文档版本。
每对比两遍（正反各一次），两次结论一致才算分出胜负，矛盾记为平局。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dotenv import load_dotenv  # noqa: E402

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parents[1]
load_dotenv(BACKEND / ".env")
sys.path.insert(0, str(BACKEND))

from config import ZHIPU_OPENAI_BASE_URL, create_chat_client, get_settings  # noqa: E402

from personas import PERSONAS, TARGET_QUESTIONS  # noqa: E402

MODEL = "glm-4"
PAIRS = [("归来版", "空白版"), ("归来版", "错配版"), ("当场版", "归来版")]

PROMPT = """你在做一次盲评。下面是同一个用户提出的同一个问题，以及两个学习助手分别给出的回答。

这位用户的偏好是：
{pref}

问题：{question}

回答 A：
{a}

回答 B：
{b}

请判断：哪一份回答的讲解方式更贴合这位用户的偏好（看讲解的组织方式，不看内容谁更全）。
如果两份在贴合程度上分不出高下，就回答平局。

只输出 JSON：{{"winner": "A" 或 "B" 或 "平局", "reason": "一句话理由"}}"""


def _client():
    return create_chat_client(
        base_url=ZHIPU_OPENAI_BASE_URL,
        api_key=get_settings().zhipu_api_key,
        model=MODEL,
    )


def _judge_once(client, *, pref: str, question: str, a: str, b: str) -> str:
    raw = client.text(
        [
            {
                "role": "user",
                "content": PROMPT.format(pref=pref, question=question, a=a, b=b),
            }
        ],
        temperature=0.0,
        deadline_at=time.monotonic() + 120,
        stage="persona_judge",
    )
    text = raw.strip()
    if text.startswith("```"):
        text = text.split("```")[1].removeprefix("json").strip()
    start, end = text.find("{"), text.rfind("}")
    try:
        body = json.loads(text[start : end + 1])
    except Exception:
        return "解析失败"
    winner = str(body.get("winner", "")).strip()
    return winner if winner in {"A", "B", "平局"} else "解析失败"


def _verdict(client, *, pref, question, x, y, x_label, y_label) -> dict:
    """正反各判一次；一致才算数。返回胜者标签或平局。"""
    w1 = _judge_once(client, pref=pref, question=question, a=x, b=y)  # A=x, B=y
    w2 = _judge_once(client, pref=pref, question=question, a=y, b=x)  # A=y, B=x
    first = {"A": x_label, "B": y_label, "平局": "平局"}.get(w1, "平局")
    second = {"A": y_label, "B": x_label, "平局": "平局"}.get(w2, "平局")
    return {
        "round1": w1,
        "round2": w2,
        "verdict": first if first == second else "平局",
        "consistent": first == second,
    }


def main() -> None:
    answers = json.loads((HERE / "answers.json").read_text(encoding="utf-8"))
    client = _client()
    records = []
    tally: dict[str, dict] = {}

    for key, persona in PERSONAS.items():
        data = answers.get(key, {})
        if "answers" not in data:
            print(f"[{key}] 没有回答，跳过")
            continue
        pref = persona["ground_truth"]
        for qi, question in enumerate(TARGET_QUESTIONS, 1):
            row = data["answers"].get(f"q{qi}", {})
            for x_label, y_label in PAIRS:
                x, y = row.get(x_label, ""), row.get(y_label, "")
                if not x or not y:
                    continue
                out = _verdict(
                    client,
                    pref=pref,
                    question=question,
                    x=x,
                    y=y,
                    x_label=x_label,
                    y_label=y_label,
                )
                rec = {
                    "persona": key,
                    "question": f"q{qi}",
                    "pair": f"{x_label} vs {y_label}",
                    **out,
                }
                records.append(rec)
                bucket = tally.setdefault(
                    rec["pair"], {x_label: 0, y_label: 0, "平局": 0}
                )
                bucket[out["verdict"]] = bucket.get(out["verdict"], 0) + 1
                print(
                    f"[{key}] q{qi} {x_label} vs {y_label} -> {out['verdict']}"
                    f" (r1={out['round1']} r2={out['round2']})"
                )
                time.sleep(1.0)

    (HERE / "judgments.json").write_text(
        json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("\n===== 汇总 =====")
    for pair, counts in tally.items():
        total = sum(counts.values())
        print(f"{pair}: {counts}  共 {total} 组")


if __name__ == "__main__":
    main()
