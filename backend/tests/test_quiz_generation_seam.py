"""出题层的接缝：prompt 模板 + 材料片段（evidence）入参 + 出处落库。

这一层要能被单独换掉（改文案 / 换材料来源 / 换模型端点都在一处），所以这里钉的
是**接口**而不是实现：

1. evidence=None 时渲染出的 prompt 与改造前逐字一致——LEGACY_PROMPT 是改造前
   函数里那段内联 f-string 的快照，改文案时同步更新它；它一变就说明「凭常识
   出题」的行为被动了。
2. evidence 非空时片段带编号进 prompt，并要求答案给出处编号。
3. 两条路径都走到底（生成 → 校验 → 落库），并断言 source_pages /
   source_chunk_ids：给了材料就有出处，没给就是 NULL。

LLM 全部在本进程里替掉：问答客户端换成真 ChatClient + httpx.MockTransport（只换
网络层），智谱校验换成假客户端。不联网、不真调模型。
"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import httpx
import pytest

from llm.chat import ChatClient
from notebook_test_utils import (
    cleanup_user,
    fetch_all,
    make_db,
    requires_db,
    unique_user,
)
from services import quiz_generation_service as module
from services.notebook_service import NotebookService

# 改造前 _generate_quiz_by_llm 里内联的 prompt（difficulty=medium，无 topic）。
# 逐字抄录，不做任何「顺手修一下」的改动。
LEGACY_PROMPT = """生成一道 中等（需要多步推理或组合概念，5-10 分钟） 的 数据库系统 题目。

要求：
1. 题目是选择题或填空题
2. 返回 JSON 格式，必须包含以下字段：
   - question: 题目文本
   - correct_answer: 标准答案
   - options: 选项列表（如果是选择题）或 null（如果是填空题）
   - explanation: 解答过程或为什么这是正确答案

示例：
{
  "question": "关系数据库中，第一范式（1NF）要求...",
  "correct_answer": "属性值必须是原子的，不能再分割",
  "options": ["A) 属性值必须是原子的", "B) 任何字段都不能为空", "C) 所有字段都是主键", "D) 表必须有外键"],
  "explanation": "1NF 的定义就是要求所有属性值都是原子的..."
}

现在生成题目（返回纯 JSON，无额外文字）："""

QUIZ_JSON = json.dumps(
    {
        "question": "时间片轮转调度下，就绪队列如何选取下一个进程？",
        "correct_answer": "取队首 [1]",
        "options": ["A) 取队首", "B) 取优先级最高", "C) 随机"],
        "explanation": "轮转调度按到达顺序排队，每次取队首。",
    },
    ensure_ascii=False,
)

EVIDENCE = [
    {
        "text": "时间片轮转把 CPU 交给就绪队列队首，用完时间片再排到队尾",
        "doc_title": "操作系统讲义",
        "page_number": 3,
        "file_id": "file-1",
    },
    {
        "text": "死锁的四个必要条件：互斥、占有并等待、不可剥夺、循环等待",
        "doc_title": "操作系统讲义",
        "page_number": 7,
        "file_id": "file-1",
    },
]


# --------------------------------------------------------------------------
# 替身：网络层以下的真实客户端 / 工厂以外的假客户端
# --------------------------------------------------------------------------


def _completion(content: str) -> dict:
    """一个合法的 ChatCompletion 响应体。"""
    return {
        "id": "chatcmpl-quiz",
        "object": "chat.completion",
        "created": 0,
        "model": "test-model",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def _chat_client(sent: list[dict]) -> ChatClient:
    """真 ChatClient + MockTransport：只换网络层，请求体照旧由它自己拼。

    sent 收集每次请求的完整 body，用例据此断言 prompt 与采样参数。
    """

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=_completion(QUIZ_JSON))

    return ChatClient(
        base_url="https://llm.invalid/v1",
        api_key="test-key",
        model="test-model",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


class _FakeZhipu:
    """替掉 config.create_zhipu_client：记下校验 prompt，返回固定难度。"""

    def __init__(self, verdict: str = "medium") -> None:
        self.prompts: list[str] = []
        completions = SimpleNamespace(create=self._create)
        self.chat = SimpleNamespace(completions=completions)
        self._verdict = verdict

    def _create(self, **kwargs):
        self.prompts.append(kwargs["messages"][0]["content"])
        message = SimpleNamespace(content=self._verdict, role="assistant")
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


# --------------------------------------------------------------------------
# 1-2. prompt：等价性 + 材料片段
# --------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_prompt_without_evidence_is_unchanged(monkeypatch):
    """evidence=None：prompt 与改造前逐字一致，采样参数也没变。"""
    sent: list[dict] = []
    monkeypatch.setattr(module, "get_chat_client", lambda: _chat_client(sent))

    quiz = await module.QuizGenerationService()._generate_quiz_by_llm(
        difficulty="medium"
    )

    assert quiz["question"].startswith("时间片轮转")
    assert sent[0]["messages"] == [{"role": "user", "content": LEGACY_PROMPT}]
    assert sent[0]["temperature"] == 0.7
    assert sent[0]["max_tokens"] == 1000


@pytest.mark.unit
@pytest.mark.asyncio
async def test_prompt_with_evidence_numbers_the_snippets(monkeypatch):
    """evidence 非空：片段带编号进 prompt，并要求答案给出处编号。"""
    sent: list[dict] = []
    monkeypatch.setattr(module, "get_chat_client", lambda: _chat_client(sent))

    await module.QuizGenerationService()._generate_quiz_by_llm(
        difficulty="medium", evidence=EVIDENCE
    )

    prompt = sent[0]["messages"][0]["content"]
    assert "[1] 操作系统讲义 第 3 页：时间片轮转把 CPU 交给就绪队列队首" in prompt
    assert "[2] 操作系统讲义 第 7 页：死锁的四个必要条件" in prompt
    assert "correct_answer 要给出来源编号" in prompt
    assert prompt.endswith("现在生成题目（返回纯 JSON，无额外文字）：")


# --------------------------------------------------------------------------
# 3. 落库：两条路径的出处列
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_evidence_round_trips_to_source_columns(monkeypatch):
    """evidence=None → 出处列为 NULL；给了两条片段 → 页码与来源标识落库。"""
    user = unique_user("t_quiz_seam")
    sent: list[dict] = []
    zhipu = _FakeZhipu("medium")

    async with make_db() as db:
        try:
            notebooks = NotebookService(session_factory=db)
            notebook_id = (await notebooks.create(user_id=user, title="出题接缝"))[
                "notebook_id"
            ]
            monkeypatch.setattr(module, "get_chat_client", lambda: _chat_client(sent))
            monkeypatch.setattr(module, "create_zhipu_client", lambda: zhipu)
            service = module.QuizGenerationService(session_factory=db)

            async def _generate(**kwargs) -> dict:
                return await service.generate_quiz_with_verification(
                    difficulty="medium",
                    quiz_type=kwargs.pop("quiz_type", "material_quiz"),
                    notebook_id=notebook_id,
                    user_id=user,
                    **kwargs,
                )

            plain = await _generate()
            grounded = await _generate(evidence=EVIDENCE)
            exam = await _generate(quiz_type="past_exam_quiz", evidence=EVIDENCE)

            assert plain["question"].startswith("时间片轮转")
            assert grounded["question"].startswith("时间片轮转")
            assert exam["quiz_type"] == "past_exam_quiz"

            # 三次都发出去了 prompt，且只有后两次带材料
            assert len(sent) == 3
            assert "参考片段" not in sent[0]["messages"][0]["content"]
            assert "参考片段" in sent[1]["messages"][0]["content"]
            assert "参考片段" in sent[2]["messages"][0]["content"]

            rows = await fetch_all(
                db,
                "SELECT id, source_chunk_ids, source_pages FROM material_quiz "
                "WHERE id = ANY(:ids)",
                {"ids": [uuid.UUID(plain["id"]), uuid.UUID(grounded["id"])]},
            )
            by_id = {str(row["id"]): row for row in rows}

            # 凭常识出题：没有出处，两列都是 NULL 而不是空数组
            assert by_id[plain["id"]]["source_pages"] is None
            assert by_id[plain["id"]]["source_chunk_ids"] is None

            assert by_id[grounded["id"]]["source_pages"] == [3, 7]
            assert by_id[grounded["id"]]["source_chunk_ids"] == ["file-1", "file-1"]

            # 两张题库表走同一份字段：真题表也记来源，不能只记教材表
            exam_rows = await fetch_all(
                db,
                "SELECT source_chunk_ids, source_pages FROM past_exam_quiz "
                "WHERE id = :id",
                {"id": uuid.UUID(exam["id"])},
            )
            assert exam_rows[0]["source_pages"] == [3, 7]
            assert exam_rows[0]["source_chunk_ids"] == ["file-1", "file-1"]
        finally:
            await cleanup_user(db, user)
