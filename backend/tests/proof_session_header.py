"""证明会话级请求头真的按会话区分：本地起一个真实 HTTP 服务，记录收到的头。

不依赖任何真实 LLM key，也不 mock 内部对象——走真实 socket + 真实 ChatClient +
真实 agent 节点函数。
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx

from agent import nodes as nodes_mod
from llm.chat import ChatClient
from tools import learning_tools

HEADER = "x-opencode-session"
received: list[dict] = []


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            payload = {}
        received.append(
            {
                "path": self.path,
                "session": self.headers.get(HEADER),
                "model": payload.get("model"),
                "response_format": (payload.get("response_format") or {}).get("type"),
                "messages": len(payload.get("messages", [])),
            }
        )
        reply = json.dumps(
            {
                "id": "chatcmpl-x",
                "object": "chat.completion",
                "created": 0,
                "model": payload.get("model", "m"),
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": '{"knowledge_points": ["进程调度"]}',
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 1,
                    "completion_tokens": 1,
                    "total_tokens": 2,
                },
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *a):
        pass


class _Msg:
    def __init__(self, c):
        self.content = c


def state(session_id: str) -> dict:
    return {
        "user_id": "alice",
        "session_id": session_id,
        "learning_path": "C",
        "document_ids": None,
        "messages": [_Msg("进程调度是什么")],
        "retrieved_context": [{"content": "进程调度是操作系统的核心功能。"}],
        "knowledge_points": ["进程调度"],
        "understanding_gaps": [],
        "exam_points": [],
        "selected_tools": ["analogy_generator"],
        "tool_results": [],
        "preference_snapshot": "",
        "final_response": "",
        "retry_count": 0,
    }


def main() -> None:
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"本地假 provider 监听 127.0.0.1:{port}\n")

    client = ChatClient(
        base_url=f"http://127.0.0.1:{port}/v1",
        api_key="test-key",
        model="deepseek-v4.1-flash",
        session_header=HEADER,
        http_client=httpx.Client(trust_env=False, timeout=10.0),
    )
    nodes_mod._llm = client
    learning_tools._llm = client

    # 两个会话交错跑，模拟真实并发用户
    print("执行序列：")
    plan = [
        ("会话A · 提取知识点", lambda: nodes_mod.extract_knowledge_points(state("conv-A"))),
        ("会话B · 提取知识点", lambda: nodes_mod.extract_knowledge_points(state("conv-B"))),
        ("会话A · 执行工具", lambda: nodes_mod.execute_tools(state("conv-A"))),
        ("会话A · 再提取一次", lambda: nodes_mod.extract_knowledge_points(state("conv-A"))),
        ("会话B · 执行工具", lambda: nodes_mod.execute_tools(state("conv-B"))),
    ]
    for label, fn in plan:
        fn()
        print(f"  ✓ {label}")

    print("\n假 provider 实际收到：")
    print(f"  {'#':<3}{'请求路径':<22}{'会话头':<12}{'model':<22}{'JSON模式'}")
    for i, r in enumerate(received, 1):
        print(
            f"  {i:<3}{r['path'][-21:]:<22}{str(r['session']):<12}"
            f"{str(r['model']):<22}{r['response_format']}"
        )

    print("\n断言：")
    expected = ["conv-A", "conv-B", "conv-A", "conv-A", "conv-B"]
    got = [r["session"] for r in received]
    print(f"  期望 {expected}")
    print(f"  实际 {got}")
    print("  同会话同值、异会话异值 →", "通过" if got == expected else "失败")

    by_session = {}
    for r in received:
        by_session.setdefault(r["session"], set()).add(r["model"])
    print("  每个会话的 model 一致 →", "通过" if all(len(v) == 1 for v in by_session.values()) else "失败")

    json_mode = [r["response_format"] for r in received if r["response_format"]]
    print("  response_format 已穿透到线上 →", "通过" if json_mode else "未命中（提取类请求应有 json_object）")

    srv.shutdown()


if __name__ == "__main__":
    main()
