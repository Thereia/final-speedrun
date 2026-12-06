"""跑四个组：当场版、归来版、空白版、错配版。

两阶段：先把两个人设的偏好文档都造出来，再跑四个组——错配版需要另一份文档，
边造边跑会拿到空文档。

文档切换全部走数据库 + 删 Redis 缓存，服务端代码一行不动。
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import dbops  # noqa: E402
from client import Client  # noqa: E402
from personas import PERSONAS, TARGET_QUESTIONS  # noqa: E402

HERE = Path(__file__).resolve().parent
OUT = HERE / "answers.json"
TURNS = json.loads((HERE / "turns.json").read_text(encoding="utf-8"))


def log(msg: str) -> None:
    print(msg, flush=True)


def build(client: Client, key: str, turns: list[str]) -> dict:
    """8 轮对话把偏好喂进去。"""
    nb = client.create_notebook(f"build-{key}")
    up = client.upload(nb)
    log(f"  [{key}] 课件入库 {up['chunk_count']} 块")
    for i, t in enumerate(turns, 1):
        body = client.ask(nb, t)
        log(f"  [{key}] 第 {i} 轮：{t} -> {len(body['response'])} 字")
        time.sleep(1.0)
    return {"notebook_id": nb, "file_id": up["file_id"]}


async def wait_review(user: str, *, timeout_s: int = 300) -> tuple[str, int]:
    """等复盘把文档写出来：版本号 ≥1 且内容非空，且稳定 5 秒不再变。"""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        content, version = await dbops.read_doc(user)
        if version >= 1 and content.strip():
            await asyncio.sleep(5)
            content2, version2 = await dbops.read_doc(user)
            if version2 == version:
                return content2, version2
        await asyncio.sleep(5)
    return await dbops.read_doc(user)


def ask_fresh(client: Client, tag: str, question: str) -> str:
    nb = client.create_notebook(tag)
    client.upload(nb)
    return client.ask(nb, question)["response"]


def main() -> None:
    only = sys.argv[1] if len(sys.argv) > 1 else None
    keys = [k for k in PERSONAS if not only or k == only]

    # ---------- 阶段一：造两个人设的偏好文档 ----------
    docs: dict[str, dict] = {}
    contexts: dict[str, dict] = {}
    for key in PERSONAS:
        persona = PERSONAS[key]
        user = persona["username"]
        log(f"===== 阶段一：{persona['label']} ({user}) =====")
        asyncio.run(dbops.reset_doc(user))
        dbops.drop_cache(user)
        client = Client(user, persona["password"])
        contexts[key] = build(client, key, TURNS[key])
        doc, version = asyncio.run(wait_review(user))
        if version < 1 or not doc.strip():
            log(f"  !! {key} 复盘没有落库")
            docs[key] = {"doc": "", "version": version}
            continue
        log(f"  [{key}] 偏好文档 v{version}，{len(doc)} 字")
        for line in doc.strip().splitlines():
            log("  | " + line)
        docs[key] = {"doc": doc, "version": version}

    result: dict = {}
    for key in keys:
        persona = PERSONAS[key]
        user = persona["username"]
        doc = docs.get(key, {}).get("doc", "")
        if not doc.strip():
            result[key] = {"error": "no_preference_doc"}
            continue

        log(f"===== 阶段二：{persona['label']} 四个组 =====")
        # 自己的文档先恢复（阶段一末尾可能停在别人身上，这里保证一致）
        asyncio.run(dbops.write_doc(user, doc))
        dbops.drop_cache(user)
        client = Client(user, persona["password"], register=False)
        other_key = next(k for k in PERSONAS if k != key)
        other_doc = docs.get(other_key, {}).get("doc", "")

        per_q: dict = {}
        for qi, question in enumerate(TARGET_QUESTIONS):
            row: dict[str, str] = {}
            row["当场版"] = client.ask(contexts[key]["notebook_id"], question)["response"]
            log(f"  Q{qi + 1} 当场版 {len(row['当场版'])} 字")

            dbops.drop_cache(user)
            row["归来版"] = ask_fresh(client, f"gui-{key}-q{qi}", question)
            log(f"  Q{qi + 1} 归来版 {len(row['归来版'])} 字")

            asyncio.run(dbops.write_doc(user, ""))
            dbops.drop_cache(user)
            row["空白版"] = ask_fresh(client, f"kong-{key}-q{qi}", question)
            log(f"  Q{qi + 1} 空白版 {len(row['空白版'])} 字")

            asyncio.run(dbops.write_doc(user, other_doc))
            dbops.drop_cache(user)
            row["错配版"] = ask_fresh(client, f"cuo-{key}-q{qi}", question)
            log(f"  Q{qi + 1} 错配版 {len(row['错配版'])} 字")

            asyncio.run(dbops.write_doc(user, doc))
            dbops.drop_cache(user)
            per_q[f"q{qi + 1}"] = row

        result[key] = {"doc": doc, "answers": per_q}

    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"saved: {OUT}")
    for key, v in result.items():
        if "error" in v:
            log(f"{key}: ERROR {v['error']}")
            continue
        n = sum(len(r) for r in v["answers"].values())
        log(f"{key}: doc {len(v['doc'])} 字, {n} 条回答")


if __name__ == "__main__":
    main()
