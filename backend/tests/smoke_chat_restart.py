"""真实环境「重启后历史仍在」实测（验收 3 的进程级证据）。

单测里「重启」= 新建图 / 仓储 / 连接池实例；这里做的是**真的换进程**：
两个 uvicorn 进程先后跑在同一个 127.0.0.1:8700 上，中间没有任何内存状态传递，
第二轮能答出第一轮说过的信息，唯一可能的来源就是 messages 表。

外部依赖全部用真实环境（.env 里的 PostgreSQL / Redis / LLM）：
- 第 1 轮：告诉模型「学号后四位是 7391」；
- 杀进程 → 起新进程；
- 第 2 轮：带同一个 conversation_id 追问「学号后四位」，回答里必须有 7391；
- 再用 GET /conversations 与 GET /conversations/{id}/messages 确认历史在库里。

不会自动收集（文件名不是 test_*.py），手动跑：
    cd backend
    .venv\\Scripts\\python.exe tests/smoke_chat_restart.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
os.chdir(BACKEND_ROOT)
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import httpx  # noqa: E402

BASE_URL = "http://127.0.0.1:8700"

# 必须绕开系统代理：httpx 默认 trust_env=True，在 Windows 上读到的代理绕过列表
# 含 IPv6 字面量 [::1]，httpx 的 URLPattern 会把它误解析成端口号，连 127.0.0.1
# 都直接抛 InvalidURL: Invalid port ':1]'（本项目 config.py 也踩过同一个坑）。
def make_client(timeout: float) -> httpx.Client:
    return httpx.Client(trust_env=False, timeout=timeout)
HEALTH_TIMEOUT = 60.0
ROUND_TIMEOUT = 240.0

passed: list[str] = []
failed: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if condition:
        passed.append(name)
        print(f"  [PASS] {name}")
    else:
        failed.append(name)
        print(f"  [FAIL] {name} {detail}")


def start_server() -> subprocess.Popen:
    """起一个真实 uvicorn 进程（不带 --reload：与 Dockerfile 的生产形态一致）。"""
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "main:app",
            "--host",
            "127.0.0.1",
            "--port",
            "8700",
            "--log-level",
            "warning",
        ],
        cwd=str(BACKEND_ROOT),
    )
    deadline = time.time() + HEALTH_TIMEOUT
    while time.time() < deadline:
        try:
            with make_client(2.0) as probe:
                resp = probe.get(f"{BASE_URL}/api/health")
            if resp.status_code == 200:
                return process
        except Exception:
            pass
        time.sleep(0.5)
    process.kill()
    raise RuntimeError("uvicorn 未在超时内就绪")


def stop_server(process: subprocess.Popen) -> None:
    process.terminate()
    try:
        process.wait(timeout=20)
    except subprocess.TimeoutExpired:  # pragma: no cover - 兜底
        process.kill()
        process.wait(timeout=10)


def sse_round(token: str, notebook_id: str, message: str, conversation_id: str | None) -> dict:
    """打一轮流式对话，返回 {conversation_id, answer, stages, sources}。"""
    payload: dict = {"message": message}
    if conversation_id:
        payload["conversation_id"] = conversation_id

    answer_parts: list[str] = []
    stages: list[str] = []
    sources: list[dict] = []
    done: dict = {}

    with make_client(ROUND_TIMEOUT) as client:
        with client.stream(
            "POST",
            f"{BASE_URL}/api/notebooks/{notebook_id}/chat/stream",
            json=payload,
            headers={"Authorization": f"Bearer {token}"},
        ) as response:
            assert response.status_code == 200, response.read()
            for line in response.iter_lines():
                if not line.strip():
                    continue
                assert line.startswith("data: "), line
                frame = json.loads(line[len("data: "):])
                kind = frame.get("type")
                if kind == "token":
                    answer_parts.append(frame["text"])
                elif kind == "stage":
                    stages.append(frame["stage"])
                elif kind == "sources":
                    sources = frame["sources"]
                elif kind == "done":
                    done = frame
                elif kind == "error":
                    raise RuntimeError(f"SSE error 帧：{frame['message']}")

    return {
        "conversation_id": done.get("conversation_id"),
        "answer": "".join(answer_parts),
        "stages": stages,
        "sources": sources,
    }


def main() -> int:
    username = f"chat_restart_{uuid.uuid4().hex[:8]}"
    password = "Smoke#2026pass"
    token: str = ""
    notebook_id: str = ""
    conversation_id: str = ""

    print(f"[1/6] 起第一个 uvicorn 进程（{BASE_URL}）")
    server = start_server()
    try:
        with make_client(60.0) as client:
            print("[2/6] 注册临时用户 + 建笔记本")
            resp = client.post(
                f"{BASE_URL}/api/auth/register",
                json={"username": username, "password": password},
            )
            check("注册成功", resp.status_code == 201, resp.text)
            token = resp.json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}

            resp = client.post(
                f"{BASE_URL}/api/notebooks",
                json={"title": "重启实测笔记本"},
                headers=headers,
            )
            check("建笔记本成功", resp.status_code == 200, resp.text)
            notebook_id = resp.json()["notebook_id"]

        print("[3/6] 第 1 轮：把一个事实告诉模型")
        first = sse_round(
            token, notebook_id, "请记住这个事实：我的学号后四位是 7391。回答『记住了』即可。", None
        )
        conversation_id = first["conversation_id"]
        check("第 1 轮返回 conversation_id", bool(conversation_id), str(first))
        check("第 1 轮阶段帧齐全", first["stages"][:2] == ["load_context", "retrieve"], str(first["stages"]))
        print(f"      第 1 轮回答：{first['answer'][:80]}")
    finally:
        print("[4/6] 杀掉进程（模拟重启）")
        stop_server(server)

    print("[5/6] 起第二个 uvicorn 进程（全新进程，内存状态清零）")
    server = start_server()
    try:
        print("[6/6] 第 2 轮：带同一个 conversation_id 追问刚才的事实")
        second = sse_round(
            token,
            notebook_id,
            "我刚才告诉你的学号后四位是多少？只回答四位数字。",
            conversation_id,
        )
        print(f"      第 2 轮回答：{second['answer'][:120]}")
        check("第 2 轮沿用同一个会话", second["conversation_id"] == conversation_id, str(second))
        check("重启后仍记得上一轮的事实（答案含 7391）", "7391" in second["answer"], second["answer"])

        with make_client(60.0) as client:
            headers = {"Authorization": f"Bearer {token}"}
            resp = client.get(f"{BASE_URL}/api/notebooks/{notebook_id}/conversations", headers=headers)
            conversations = resp.json()["conversations"] if resp.status_code == 200 else []
            check(
                "会话列表里能看到这个会话（2 条消息起）",
                any(
                    row["conversation_id"] == conversation_id and row["message_count"] >= 2
                    for row in conversations
                ),
                json.dumps(conversations, ensure_ascii=False)[:300],
            )

            resp = client.get(
                f"{BASE_URL}/api/notebooks/{notebook_id}/conversations/{conversation_id}/messages",
                headers=headers,
            )
            messages = resp.json()["messages"] if resp.status_code == 200 else []
            roles = [row["role"] for row in messages]
            check(
                "messages 表里按顺序存着 user/assistant",
                roles[:2] == ["user", "assistant"] and len(messages) >= 4,
                str(roles),
            )
            check(
                "第一轮的问答在被读回来的历史里",
                any("7391" in row["content"] for row in messages if row["role"] == "user"),
                json.dumps(messages, ensure_ascii=False)[:300],
            )
    finally:
        stop_server(server)
        print("      两个进程都已退出")

    print()
    print(f"通过 {len(passed)} 项，失败 {len(failed)} 项")
    if failed:
        for name in failed:
            print(f"  - {name}")
        return 1
    print("结论：进程重启后，对话历史从 messages 表重建成功，多轮上下文未断。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
