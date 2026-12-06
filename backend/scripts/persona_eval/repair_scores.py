"""补分：把"三个维度全是 0"的格子重新打分。

全 0 只有一个来源：打分模型返回的 JSON 键名不对或干脆没给分，被 `body.get(k, 0)`
兜成 0——回答本身有 500 多字，不可能三项全 0。所以这里只重打这些格子，
并且改判"重试两次仍全 0 就记为 None"，不再把解析失败当成 0 分。

用法：python scripts/persona_eval/repair_scores.py [key ...]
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

from personas_r2 import RUBRICS  # noqa: E402

from config import ZHIPU_OPENAI_BASE_URL, create_chat_client, get_settings  # noqa: E402

MODEL = "glm-4"

PROMPT = """你是教学评价员。下面是一位用户的偏好，以及一段学习助手给出的回答。

用户偏好：{pref}

待评回答：
{answer}

请按三个维度打分（分数必须是不超过上限的整数，每一项都要给，不能留空、不能全 0）：
{dims}

只输出 JSON，键名与上面三个维度完全一致，例如：{example}
"""


def score(client, direction: str, answer: str) -> dict:
    spec = RUBRICS[direction]
    keys = [k for k, _, _ in spec["dims"]]
    caps = {k: c for k, _, c in spec["dims"]}
    dims = "\n".join(f"- {k}（0–{c} 分）：{d}" for k, d, c in spec["dims"])
    example = "{" + ", ".join(f'"{k}": 0' for k in keys) + "}"
    for attempt in range(3):
        raw = client.text(
            [{"role": "user", "content": PROMPT.format(
                pref=spec["pref"], answer=answer, dims=dims, example=example)}],
            temperature=0.0,
            deadline_at=time.monotonic() + 120,
            stage="persona_score_repair",
        )
        text = raw.strip()
        if text.startswith("```"):
            text = text.split("```")[1].removeprefix("json").strip()
        try:
            body = json.loads(text[text.find("{"): text.rfind("}") + 1])
        except Exception:
            continue
        clean = {k: max(0, min(int(body.get(k, 0)), caps[k])) for k in keys}
        if sum(clean.values()) > 0:
            clean["total"] = sum(clean.values())
            return clean
    return {"total": None}


def main() -> None:
    keys = sys.argv[1:] or [p.stem.removeprefix("result_") for p in HERE.glob("result_*.json")]
    client = create_chat_client(
        base_url=ZHIPU_OPENAI_BASE_URL,
        api_key=get_settings().zhipu_api_key,
        model=MODEL,
    )
    for key in keys:
        path = HERE / f"result_{key}.json"
        d = json.loads(path.read_text(encoding="utf-8"))
        if "scores" not in d:
            continue
        changed = 0
        for q, arms in d["scores"].items():
            for arm, s in arms.items():
                dims = [v for k, v in s.items() if k != "total"]
                if sum(dims) != 0:
                    continue
                new = score(client, d["direction"], d["answers"][q][arm])
                d["scores"][q][arm] = new
                changed += 1
                print(f"[{key}] {q} {arm} 重打 -> {new}")
        if changed:
            path.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[{key}] 修了 {changed} 格")


if __name__ == "__main__":
    main()
