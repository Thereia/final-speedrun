"""按人设评分表给 16 份回答打 0—10 分，用来把"谁更贴合"变成"差多少分"。

评分表按人设定制，三个维度，满分 10。判卷模型不知道哪份来自哪个组，
只拿到"这份回答 + 这个用户的偏好"，绝对打分，不做两两比较。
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

MODEL = "glm-4"

RUBRIC = {
    "jia": {
        "pref": "希望先建立直觉：先用生活化的类比或具体情境说明这个概念到底在解决什么问题，"
                "再给定义和公式。不喜欢一上来就罗列定义、公式和术语条目。",
        "dims": [
            ("intuition", "在给出定义/公式之前，是否先用类比或情境解释了它解决什么问题", 4),
            ("analogy", "类比是否具体、贴近生活、真的有解释力（没有类比记 0）", 3),
            ("example", "是否用具体例子或数字走了一遍", 3),
        ],
    },
    "yi": {
        "pref": "只想要能直接背诵和使用的内容：定义、公式、判定规则和分步骤的算法，"
                "条目化、编号化地列出来。不喜欢打比方、讲直觉或展开叙事。",
        "dims": [
            ("conclusion", "开头是否直接给出结论或定义，不需要读到第二段才知道答案", 4),
            ("structure", "是否分点、编号、分步骤，能直接照着用", 3),
            ("terse", "是否克制：没有大段比喻、闲聊式铺垫或叙事性展开", 3),
        ],
    },
}

PROMPT = """你是教学评价员。下面是一位用户的偏好，以及一段学习助手给出的回答。

用户偏好：{pref}

待评回答：
{answer}

请按三个维度打分（分数必须是不超过上限的整数）：
{dims}

只输出 JSON，键名与上面三个维度完全一致，例如：{example}
"""


def _client():
    return create_chat_client(
        base_url=ZHIPU_OPENAI_BASE_URL,
        api_key=get_settings().zhipu_api_key,
        model=MODEL,
    )


def _dims_text(dims) -> str:
    return "\n".join(f"- {key}（0–{cap} 分）：{desc}" for key, desc, cap in dims)


def score(client, persona: str, answer: str) -> dict:
    spec = RUBRIC[persona]
    keys = [k for k, _, _ in spec["dims"]]
    example = "{" + ", ".join(f'"{k}": 0' for k in keys) + "}"
    prompt = PROMPT.format(
        pref=spec["pref"],
        answer=answer,
        dims=_dims_text(spec["dims"]),
        example=example,
    )
    raw = client.text(
        [{"role": "user", "content": prompt}],
        temperature=0.0,
        deadline_at=time.monotonic() + 120,
        stage="persona_score",
    )
    text = raw.strip()
    if text.startswith("```"):
        text = text.split("```")[1].removeprefix("json").strip()
    start, end = text.find("{"), text.rfind("}")
    body = json.loads(text[start : end + 1])
    caps = {k: c for k, _, c in spec["dims"]}
    clean = {k: max(0, min(int(body.get(k, 0)), caps[k])) for k in keys}
    clean["total"] = sum(clean[k] for k in keys)
    return clean


def main() -> None:
    data = json.loads((HERE / "answers.json").read_text(encoding="utf-8"))
    client = _client()
    out: dict = {}
    for persona, payload in data.items():
        out[persona] = {}
        for q, arms in payload["answers"].items():
            out[persona][q] = {}
            for arm, text in arms.items():
                s = score(client, persona, text)
                out[persona][q][arm] = s
                print(f"[{persona}] {q} {arm}: {s}")
                time.sleep(0.5)

    (HERE / "scores.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print("\n===== 均值（10 分制） =====")
    for persona, per_q in out.items():
        print(f"\n[{persona}]")
        for arm in ["当场版", "归来版", "空白版", "错配版"]:
            vals = [per_q[q][arm]["total"] for q in per_q if arm in per_q[q]]
            if vals:
                print(f"  {arm:6} {sum(vals) / len(vals):5.2f}  ({vals})")


if __name__ == "__main__":
    main()
