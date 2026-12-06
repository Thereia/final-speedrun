"""用 glm-4 生成两个人设的 8 轮话术，冻结到 turns.json。

冻结的理由：实验要可复现。每次跑都重新让模型现编，两次结果没法比。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from dotenv import load_dotenv  # noqa: E402

BACKEND = Path(__file__).resolve().parents[2]
load_dotenv(BACKEND / ".env")
sys.path.insert(0, str(BACKEND))

from config import ZHIPU_OPENAI_BASE_URL, create_chat_client, get_settings  # noqa: E402

from personas import PERSONAS, turn_prompt  # noqa: E402

OUT = Path(__file__).resolve().parent / "turns.json"
MODEL = "glm-4"


def _client():
    return create_chat_client(
        base_url=ZHIPU_OPENAI_BASE_URL,
        api_key=get_settings().zhipu_api_key,
        model=MODEL,
    )


def _parse(raw: str) -> list[str]:
    text = raw.strip()
    if text.startswith("```"):
        text = text.split("```")[1]
        text = text.removeprefix("json").strip()
    start, end = text.find("["), text.rfind("]")
    data = json.loads(text[start : end + 1])
    turns = [str(t).strip() for t in data if str(t).strip()]
    if len(turns) != 8:
        raise ValueError(f"期望 8 轮，实际 {len(turns)}")
    return turns


def main() -> None:
    client = _client()
    out: dict[str, list[str]] = {}
    for key, persona in PERSONAS.items():
        raw = client.text(
            [{"role": "user", "content": turn_prompt(persona)}],
            temperature=0.7,
            deadline_at=time.monotonic() + 120,
            stage="persona_turns",
        )
        turns = _parse(raw)
        out[key] = turns
        print(f"[{persona['label']}] {len(turns)} 轮")
        for i, t in enumerate(turns, 1):
            print(f"  {i}. {t}")
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("saved:", OUT)


if __name__ == "__main__":
    main()
