"""跑一个人设的全部四组，并给 12 份回答打分。

用法：python scripts/persona_eval/run_persona.py jia1

一个进程只管一个账号：建对话、等偏好文档落库、跑四组、打分、写 result_<key>.json。
六个人设互不依赖（错配组用的是 personas_r2.CROSS_DOCS 里的固定文档），
所以可以六个进程并行。
"""

from __future__ import annotations

import asyncio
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

import dbops  # noqa: E402
from client import Client  # noqa: E402
from personas_r2 import CROSS_DOCS, PERSONAS, RUBRICS, TARGET_QUESTIONS  # noqa: E402

from config import ZHIPU_OPENAI_BASE_URL, create_chat_client, get_settings  # noqa: E402

SCORE_MODEL = "glm-4"
ARMS = ["当场版", "归来版", "空白版", "错配版"]


def log(msg: str) -> None:
    print(msg, flush=True)


# ----------------------------------------------------------------- 评分
def score_client():
    return create_chat_client(
        base_url=ZHIPU_OPENAI_BASE_URL,
        api_key=get_settings().zhipu_api_key,
        model=SCORE_MODEL,
    )


PROMPT = """你是教学评价员。下面是一位用户的偏好，以及一段学习助手给出的回答。

用户偏好：{pref}

待评回答：
{answer}

请按三个维度打分（分数必须是不超过上限的整数）：
{dims}

只输出 JSON，键名与上面三个维度完全一致，例如：{example}
"""


def score_one(client, direction: str, answer: str) -> dict:
    spec = RUBRICS[direction]
    keys = [k for k, _, _ in spec["dims"]]
    dims = "\n".join(f"- {k}（0–{c} 分）：{d}" for k, d, c in spec["dims"])
    example = "{" + ", ".join(f'"{k}": 0' for k in keys) + "}"
    raw = client.text(
        [{"role": "user", "content": PROMPT.format(
            pref=spec["pref"], answer=answer, dims=dims, example=example)}],
        temperature=0.0,
        deadline_at=time.monotonic() + 120,
        stage="persona_score",
    )
    text = raw.strip()
    if text.startswith("```"):
        text = text.split("```")[1].removeprefix("json").strip()
    body = json.loads(text[text.find("{"): text.rfind("}") + 1])
    caps = {k: c for k, _, c in spec["dims"]}
    clean = {k: max(0, min(int(body.get(k, 0)), caps[k])) for k in keys}
    clean["total"] = sum(clean[k] for k in keys)
    return clean


# ----------------------------------------------------------------- 系统侧
def build(client: Client, key: str, turns: list[str]) -> dict:
    nb = client.create_notebook(f"r2-build-{key}")
    up = client.upload(nb)
    log(f"  [{key}] 课件入库 {up['chunk_count']} 块")
    for i, t in enumerate(turns, 1):
        body = client.ask(nb, t)
        log(f"  [{key}] 第 {i} 轮：{t} -> {len(body['response'])} 字")
        time.sleep(0.8)
    return {"notebook_id": nb}


async def wait_review(user: str, *, timeout_s: int = 360) -> tuple[str, int]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        content, version = await dbops.read_doc(user)
        if version >= 1 and content.strip():
            await asyncio.sleep(5)
            c2, v2 = await dbops.read_doc(user)
            if v2 == version:
                return c2, v2
        await asyncio.sleep(5)
    return await dbops.read_doc(user)


def ask_fresh(client: Client, tag: str, question: str) -> str:
    nb = client.create_notebook(tag)
    client.upload(nb)
    return client.ask(nb, question)["response"]


def main() -> None:
    key = sys.argv[1]
    persona = PERSONAS[key]
    user = persona["username"]
    direction = persona["direction"]
    cross = CROSS_DOCS["terse" if direction == "intuition" else "intuition"]

    turns = json.loads((HERE / "turns_r2.json").read_text(encoding="utf-8"))[key]
    log(f"===== {persona['label']} ({user}) 方向 {direction} =====")

    asyncio.run(dbops.reset_doc(user))
    dbops.drop_cache(user)
    client = Client(user, persona["password"])
    ctx = build(client, key, turns)
    doc, version = asyncio.run(wait_review(user))
    if version < 1 or not doc.strip():
        log(f"  !! {key} 复盘没有落库，作废")
        (HERE / f"result_{key}.json").write_text(
            json.dumps({"key": key, "error": "no_preference_doc"}, ensure_ascii=False),
            encoding="utf-8",
        )
        return
    log(f"  [{key}] 偏好文档 v{version}，{len(doc)} 字")
    for line in doc.strip().splitlines():
        log("  | " + line)

    scorer = score_client()
    answers: dict = {}
    scores: dict = {}
    for qi, question in enumerate(TARGET_QUESTIONS, 1):
        row, srow = {}, {}
        row["当场版"] = client.ask(ctx["notebook_id"], question)["response"]

        dbops.drop_cache(user)
        row["归来版"] = ask_fresh(client, f"r2-gui-{key}-q{qi}", question)

        asyncio.run(dbops.write_doc(user, ""))
        dbops.drop_cache(user)
        row["空白版"] = ask_fresh(client, f"r2-kong-{key}-q{qi}", question)

        asyncio.run(dbops.write_doc(user, cross))
        dbops.drop_cache(user)
        row["错配版"] = ask_fresh(client, f"r2-cuo-{key}-q{qi}", question)

        asyncio.run(dbops.write_doc(user, doc))
        dbops.drop_cache(user)

        for arm in ARMS:
            srow[arm] = score_one(scorer, direction, row[arm])
            log(f"  [{key}] q{qi} {arm}: {srow[arm]['total']}/10 {srow[arm]}")
        answers[f"q{qi}"] = row
        scores[f"q{qi}"] = srow

    payload = {
        "key": key,
        "label": persona["label"],
        "direction": direction,
        "doc": doc,
        "answers": answers,
        "scores": scores,
    }
    (HERE / f"result_{key}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    means = {}
    for arm in ARMS:
        vals = [scores[f"q{i}"][arm]["total"] for i in range(1, len(TARGET_QUESTIONS) + 1)]
        means[arm] = round(sum(vals) / len(vals), 2)
    log(f"  [{key}] 均值 {means}")
    log(f"DONE {key} {json.dumps(means, ensure_ascii=False)}")


if __name__ == "__main__":
    main()
