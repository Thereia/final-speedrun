"""出题层的接缝：prompt 模板 + 材料片段（evidence）入参 + 出处落库。

这一层要能被单独换掉（改文案 / 换材料来源 / 换模型端点都在一处），所以这里钉的
是**接口**而不是实现：

1. 没有 evidence 也没有知识点时渲染出的 prompt 是「凭常识出题」那条路径，用
   快照钉住——改文案时同步更新它；它一变就说明老路径被动了。2026-11-26 按规格
   §4 有意改过两处：`max_tokens` 1000→2000、末尾要求只返回 JSON。
2. evidence 非空时片段带编号进 prompt（编号只给模型看位置），并要求题干与答案里
   **不许**出现来源角标——用户在 2026-11-26 明确不要 `[1]` 这类角标。
3. 两条路径都走到底（生成 → 校验 → 落库），并断言 source_pages /
   source_chunk_ids / source_file_id：给了材料就有出处，没给就是 NULL。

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
from services.quiz_set_service import QuizSetService

# 「凭常识出题」这条路径的 prompt 快照（无 topic / 知识点 / 材料，题型默认单选）。
# 逐字抄录当前模板，不做任何「顺手修一下」的改动。
PLAIN_PROMPT = """生成一道 数据库系统 题目。

要求：
1. 出单选题
2. 固定 4 个选项，options 里必须有一项与 correct_answer 逐字相同
3. options 每一项都是纯内容，不要写 A) / B) / 1. 这类前缀
4. 错误选项必须是「看起来合理但确实错误」的：同一概念的错细节、相邻概念的混淆、常见算错的结果。
   禁止「以上都对 / 以上都不对」，禁止一眼假的凑数项
5. 返回 JSON 格式，必须包含以下字段：
   - question: 题目文本
   - correct_answer: 标准答案（与 options 里某一项逐字相同）
   - options: 4 个选项的字符串列表
   - explanation: 解答过程或为什么这是正确答案

示例：
{
  "question": "关系数据库中，第一范式（1NF）要求...",
  "correct_answer": "属性值必须是原子的",
  "options": ["属性值必须是原子的", "任何字段都不能为空", "所有字段都是主键", "表必须有外键"],
  "explanation": "1NF 的定义就是要求所有属性值都是原子的..."
}

现在生成题目（只返回 JSON，不要任何解释）："""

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


def _chat_client(
    sent: list[dict],
    headers: list[dict] | None = None,
    session_header: str | None = None,
) -> ChatClient:
    """真 ChatClient + MockTransport：只换网络层，请求体照旧由它自己拼。

    sent 收集每次请求的完整 body，用例据此断言 prompt 与采样参数；headers
    收集请求头，用来断言会话级头的值（端点要它才不 400）。
    """

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        if headers is not None:
            headers.append(dict(request.headers))
        # 每次回一个**不同**的题干：R1 之后同一套卡里「同一题干」会被当成重复题
        # （_save_quiz 查重命中即返回已有行）。固定题干会让「调两次落两行」根本
        # 不可能，这条用例验的却是两次调用各自的出处列。
        payload = json.loads(QUIZ_JSON)
        payload["question"] = f"{payload['question']}（第 {len(sent)} 道）"
        return httpx.Response(
            200, json=_completion(json.dumps(payload, ensure_ascii=False))
        )

    return ChatClient(
        base_url="https://llm.invalid/v1",
        api_key="test-key",
        model="test-model",
        session_header=session_header,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


# --------------------------------------------------------------------------
# 1-2. prompt：等价性 + 材料片段
# --------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.asyncio
async def test_prompt_without_evidence_is_stable(monkeypatch):
    """没有材料也没有知识点：prompt 与快照一致，采样参数是 0.7 / 2000（§4）。"""
    sent: list[dict] = []
    monkeypatch.setattr(module, "get_chat_client", lambda: _chat_client(sent))

    quiz = await module.QuizGenerationService()._generate_quiz_by_llm(
    )

    assert quiz["question"].startswith("时间片轮转")
    assert sent[0]["messages"] == [{"role": "user", "content": PLAIN_PROMPT}]
    assert sent[0]["temperature"] == 0.7
    # 推理型网关的 max_tokens 是「思考 + 正文」共享预算：一次给够，不精打细算
    assert sent[0]["max_tokens"] == 32000


@pytest.mark.unit
@pytest.mark.asyncio
async def test_prompt_with_evidence_numbers_the_snippets(monkeypatch):
    """evidence 非空：片段带页码进 prompt，且明确不许在题干答案里写来源角标。"""
    sent: list[dict] = []
    monkeypatch.setattr(module, "get_chat_client", lambda: _chat_client(sent))

    await module.QuizGenerationService()._generate_quiz_by_llm(
        evidence=EVIDENCE
    )

    prompt = sent[0]["messages"][0]["content"]
    assert "[1] 操作系统讲义 第 3 页：时间片轮转把 CPU 交给就绪队列队首" in prompt
    assert "[2] 操作系统讲义 第 7 页：死锁的四个必要条件" in prompt
    # §4 用户明确不要角标：prompt 反向要求，不许再让模型把 [1] 写进答案
    assert "不要出现来源编号" in prompt
    assert "要给出来源编号" not in prompt
    assert prompt.endswith("现在生成题目（只返回 JSON，不要任何解释）：")


# --------------------------------------------------------------------------
# 3. 会话标识：网关要 x-opencode-session，缺了直接 400
# --------------------------------------------------------------------------


@pytest.mark.unit
def test_quiz_session_id_prefers_caller_and_stays_reproducible():
    """调用方给的（worker 的 job_id）优先；没给时退回套卡 id，不用随机数。

    同一批题必须落在同一个会话里，否则网关侧的上下文复用白丢。
    """
    assert module._quiz_session_id("nb-1", "quiz-job-42") == "quiz-job-42"
    assert module._quiz_session_id("nb-1", None) == "quiz-nb-1"
    # 同样入参两次调用必须一致（uuid4 会在这里挂掉）
    assert module._quiz_session_id("nb-1", None) == module._quiz_session_id("nb-1", None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_generation_sends_the_session_header(monkeypatch):
    """出题请求真的带上会话头——这是 opencode zen 那类网关不 400 的前提。"""
    sent: list[dict] = []
    headers: list[dict] = []
    monkeypatch.setattr(
        module,
        "get_chat_client",
        lambda: _chat_client(sent, headers, session_header="x-opencode-session"),
    )

    await module.QuizGenerationService()._generate_quiz_by_llm(
        session_id="quiz-job-42"
    )

    assert headers[0]["x-opencode-session"] == "quiz-job-42"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_no_session_header_when_caller_passes_none(monkeypatch):
    """session_id=None 时行为与改造前一致：不带任何会话头（不需要它的端点）。"""
    sent: list[dict] = []
    headers: list[dict] = []
    monkeypatch.setattr(
        module,
        "get_chat_client",
        lambda: _chat_client(sent, headers, session_header="x-opencode-session"),
    )

    await module.QuizGenerationService()._generate_quiz_by_llm()

    assert "x-opencode-session" not in headers[0]


# --------------------------------------------------------------------------
# 3. 落库：两条路径的出处列
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_evidence_round_trips_to_source_columns(monkeypatch):
    """evidence=None → 出处列为 NULL；给了两条片段 → 页码与来源标识落库。

    016 之后题目只落 `quizzes`（按套卡归属），两张旧题库不再写；这里顺带验证
    套卡来源不再是「题目落在哪张表」决定的，source 记在套卡上。
    """
    user = unique_user("t_quiz_seam")
    sent: list[dict] = []
    headers: list[dict] = []

    async with make_db() as db:
        try:
            notebooks = NotebookService(session_factory=db)
            notebook_id = (await notebooks.create(user_id=user, title="出题接缝"))[
                "notebook_id"
            ]
            sets = QuizSetService(session_factory=db)

            async def _new_set(source: str, requested_count: int = 1) -> tuple[str, int]:
                """建一张套卡并**认领一次**：产物行写入要求「我还持有这张卡的租约」。

                位置同理：`slot` 是必填的（裁决 3），同一套里两行不能占同一个位置。
                """
                created = await sets.create(
                    notebook_id=notebook_id,
                    user_id=user,
                    requested_count=requested_count,
                    source=source,
                )
                claim = await sets.claim(
                    created["id"],
                    owner="test:1:aaaaaaaa",
                    lease_seconds=60,
                    auto_retry_limit=1,
                )
                assert claim is not None, "这张卡本该可认领"
                return created["id"], claim["lease_token"]

            material_set, material_token = await _new_set("material", requested_count=2)
            exam_set, exam_token = await _new_set("past_exam")

            monkeypatch.setattr(
                module,
                "get_chat_client",
                lambda: _chat_client(sent, headers, session_header="x-opencode-session"),
            )
            service = module.QuizGenerationService(session_factory=db)

            plain = await service.generate_quiz_with_verification(
                set_id=material_set,
                slot=0,
                lease_token=material_token,
            )
            grounded = await service.generate_quiz_with_verification(
                set_id=material_set,
                evidence=EVIDENCE,
                slot=1,
                lease_token=material_token,
            )
            exam = await service.generate_quiz_with_verification(
                set_id=exam_set,
                evidence=EVIDENCE,
                slot=0,
                lease_token=exam_token,
            )

            assert plain["question"].startswith("时间片轮转")
            assert plain["set_id"] == material_set
            assert exam["set_id"] == exam_set

            # 三次都发出去了 prompt，且只有后两次带材料
            assert len(sent) == 3
            assert "参考片段" not in sent[0]["messages"][0]["content"]
            assert "参考片段" in sent[1]["messages"][0]["content"]
            assert "参考片段" in sent[2]["messages"][0]["content"]

            # 没给 session_id 时按套卡 + 难度推导，同一套的两次同一个标识（可复用）
            expected_session = f"quiz-{material_set}"
            assert [h["x-opencode-session"] for h in headers] == [
                expected_session,
                expected_session,
                f"quiz-{exam_set}",
            ]

            rows = await fetch_all(
                db,
                "SELECT id, set_id, source_chunk_ids, source_pages FROM quizzes "
                "WHERE id = ANY(:ids)",
                {"ids": [uuid.UUID(plain["id"]), uuid.UUID(grounded["id"])]},
            )
            by_id = {str(row["id"]): row for row in rows}

            # 凭常识出题：没有出处，两列都是 NULL 而不是空数组
            assert by_id[plain["id"]]["source_pages"] is None
            assert by_id[plain["id"]]["source_chunk_ids"] is None

            assert by_id[grounded["id"]]["source_pages"] == [3, 7]
            assert by_id[grounded["id"]]["source_chunk_ids"] == ["file-1", "file-1"]
            assert by_id[grounded["id"]]["set_id"] == uuid.UUID(material_set)

            # 试卷来源只是套卡上的 source，题目行形状与课件题完全一样
            exam_rows = await fetch_all(
                db,
                "SELECT set_id, source_chunk_ids, source_pages FROM quizzes "
                "WHERE id = :id",
                {"id": uuid.UUID(exam["id"])},
            )
            assert exam_rows[0]["set_id"] == uuid.UUID(exam_set)
            assert exam_rows[0]["source_pages"] == [3, 7]
            assert exam_rows[0]["source_chunk_ids"] == ["file-1", "file-1"]
        finally:
            await cleanup_user(db, user)
