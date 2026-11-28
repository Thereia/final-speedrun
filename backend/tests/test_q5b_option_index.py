"""Q5b §4：选择题比选项下标（`option_index`）。

前端点的是第几项，后端就按第几项判——不再让「选中的那串文字」与 `correct_answer`
比。四步顺序写死在服务层（施工单 §4.1）：

```
① 题型不是选择题，却传了 option_index → 400
② options 不是非空 list，却传了 option_index → 400
③ 0 <= index < len(options) 不成立 → 400
④ 用户答案 = options[index]（存库与回响应都用这个值），并记 quiz_option_index_used
⑤ option_index 缺省 → 回退成「用 user_answer 文本比」（老客户端照旧）
```

②③ 之所以要单列：`options` 为 NULL 时直接取长度是 `TypeError` → 500。
每一步都是 400，不是 500——测试冲的就是这条。
"""

from __future__ import annotations

import json
import threading
import uuid
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import text

from notebook_test_utils import (
    cleanup_user,
    db_available,
    fetch_all,
    headers_for,
    unique_user,
)
from services import quiz_judge_service as judge_module
from services.notebook_service import NotebookService
from services.quiz_set_service import QuizSetService

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not db_available(), reason="需要真实 PostgreSQL（存进库的 user_answer 要看真行）"
    ),
]

_OPTIONS = ["A. 10%", "B. 20%", "C. 30%"]
# 正确项 = options[1]；它的裸值同时是 `correct_answer`（出题 prompt 教的就是这样）
_ANSWER = "20%"


# --------------------------------------------------------------------------
# 造数
# --------------------------------------------------------------------------


async def _seed(db) -> dict:
    user = unique_user("t_q5b_idx")
    created_nb = await NotebookService(session_factory=db).create(user_id=user, title="下标")
    notebook_id = created_nb["notebook_id"]
    created = await QuizSetService(session_factory=db).create(
        notebook_id=notebook_id,
        user_id=user,
        requested_count=2,
        quiz_types=["single_choice", "fill_blank"],
    )
    return {"user": user, "notebook_id": notebook_id, "set_id": created["id"]}


async def _add_quiz(
    db,
    *,
    set_id: str,
    slot: int,
    quiz_type: str = "single_choice",
    question: str = "命中率是多少？",
    correct_answer: str = _ANSWER,
    options: list[str] | None = None,
) -> str:
    quiz_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO quizzes
                    (id, set_id, slot, question, correct_answer, options, quiz_type,
                     created_at, updated_at)
                VALUES (:id, :set_id, :slot, :q, :a, CAST(:options AS jsonb), :quiz_type,
                        now(), now())
                """
            ),
            {
                "id": quiz_id,
                "set_id": uuid.UUID(set_id),
                "slot": slot,
                "q": question,
                "a": correct_answer,
                "options": json.dumps(options, ensure_ascii=False) if options else None,
                "quiz_type": quiz_type,
            },
        )
        await session.commit()
    return str(quiz_id)


class _StubJudge:
    """判卷模型替身：选择题一次都不该调到它。"""

    def __init__(self) -> None:
        self.calls = 0
        self._lock = threading.Lock()

    def text_with_finish_reason(self, messages, **kwargs):
        with self._lock:
            self.calls += 1
        return json.dumps({"verdict": "correct", "covered": [], "missing": [], "reason": "嗯"}), "stop"


class _RecordingLogger:
    """记录 structlog 事件名（本仓库的 structlog 不走 stdlib logging，caplog 收不到）。"""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def debug(self, event, **kwargs):
        self.events.append((event, kwargs))

    def info(self, event, **kwargs):
        self.events.append((event, kwargs))

    def warning(self, event, **kwargs):
        self.events.append((event, kwargs))

    def error(self, event, **kwargs):
        self.events.append((event, kwargs))

    def names(self) -> list[str]:
        return [event for event, _ in self.events]


@asynccontextmanager
async def _client(monkeypatch, db, tmp_path):
    from notebook_test_utils import make_client

    async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
        yield client


async def _submit(
    client,
    seed: dict,
    quiz_id: str,
    answer: str,
    *,
    option_index: int | None = None,
):
    body: dict = {"user_answer": answer, "time_spent_seconds": 2}
    if option_index is not None:
        body["option_index"] = option_index
    return await client.post(
        f"/api/notebooks/{seed['notebook_id']}/quizzes/{quiz_id}/submit",
        json=body,
        params={"quiz_type": "material_quiz"},
        headers=headers_for(seed["user"]),
    )


async def _rows(db, user: str) -> list[dict]:
    return await fetch_all(
        db,
        "SELECT user_answer, is_correct, judge_verdict FROM user_quiz_history"
        " WHERE user_id = :uid ORDER BY attempt_number",
        {"uid": user},
    )


# --------------------------------------------------------------------------
# #13 / #17 传下标判对：取 options[index] 比，存库与响应都是那个值
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_option_index_decides_the_answer(db, monkeypatch, tmp_path):
    """#13：`option_index=1` → 取 `options[1]` 比。

    请求里的文字故意写成一句废话：只有下标能判对，用文字比这次提交会是错题。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0, options=_OPTIONS)
    stub = _StubJudge()
    monkeypatch.setattr(judge_module, "get_chat_client", lambda: stub)
    try:
        async with _client(monkeypatch, db, tmp_path) as client:
            resp = await _submit(client, seed, quiz_id, "我选第二个", option_index=1)

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["is_correct"] is True
        assert body["judge_verdict"] == "correct"
        assert body["correct_answer"] == _ANSWER
        assert stub.calls == 0
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_response_matches_the_stored_answer(db, monkeypatch, tmp_path):
    """#17：响应 `user_answer` == 库里 `user_answer` == `options[index]`。

    冲的是「响应回请求传的那串字、库里存选项原文」：两个字符串会让界面上的
    「你的答案」在刷新前后变样。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0, options=_OPTIONS)
    monkeypatch.setattr(judge_module, "get_chat_client", lambda: _StubJudge())
    try:
        async with _client(monkeypatch, db, tmp_path) as client:
            resp = await _submit(client, seed, quiz_id, "B", option_index=1)

        assert resp.status_code == 200, resp.text
        assert resp.json()["user_answer"] == _OPTIONS[1]
        rows = await _rows(db, seed["user"])
        assert [row["user_answer"] for row in rows] == [_OPTIONS[1]]
    finally:
        await cleanup_user(db, seed["user"])


# --------------------------------------------------------------------------
# #14 / #15 / #16 三个 400（不是 500）
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_out_of_range_option_index_is_400(db, monkeypatch, tmp_path):
    """#14：`option_index=9` → 400，且这一行根本不该落库。"""
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0, options=_OPTIONS)
    monkeypatch.setattr(judge_module, "get_chat_client", lambda: _StubJudge())
    try:
        async with _client(monkeypatch, db, tmp_path) as client:
            resp = await _submit(client, seed, quiz_id, "我选第十个", option_index=9)

        assert resp.status_code == 400, resp.text
        assert await _rows(db, seed["user"]) == []
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_option_index_on_a_fill_blank_question_is_400(db, monkeypatch, tmp_path):
    """#15：填空题传 `option_index` → 400（不是 500）。

    先判题型，再碰 options：填空题的 options 是 NULL，先取长度就是 TypeError。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=1, quiz_type="fill_blank",
        question="命中率是多少？", correct_answer=_ANSWER,
    )
    monkeypatch.setattr(judge_module, "get_chat_client", lambda: _StubJudge())
    try:
        async with _client(monkeypatch, db, tmp_path) as client:
            resp = await _submit(client, seed, quiz_id, "20%", option_index=0)

        assert resp.status_code == 400, resp.text
        assert await _rows(db, seed["user"]) == []
    finally:
        await cleanup_user(db, seed["user"])


@pytest.mark.asyncio
async def test_option_index_with_null_options_is_400(db, monkeypatch, tmp_path):
    """#16：选择题但 `options` 是 NULL（脏数据）→ 400，不是 TypeError 的 500。

    这条和 #15 分开：题型闸门过了才轮到「options 是不是非空 list」这一步。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(
        db, set_id=seed["set_id"], slot=0, quiz_type="single_choice", options=None,
    )
    monkeypatch.setattr(judge_module, "get_chat_client", lambda: _StubJudge())
    try:
        async with _client(monkeypatch, db, tmp_path) as client:
            resp = await _submit(client, seed, quiz_id, "20%", option_index=0)

        assert resp.status_code == 400, resp.text
        assert await _rows(db, seed["user"]) == []
    finally:
        await cleanup_user(db, seed["user"])


# --------------------------------------------------------------------------
# #18 覆盖要留痕
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_option_index_override_is_logged(db, monkeypatch, tmp_path):
    """#18：传下标时有一条 `quiz_option_index_used`。

    不记这一条，前端拿旧 options 渲染的 bug（下标与文字对不上）永远查不出来。
    """
    from services import quiz_submission_service as submission_module

    recorder = _RecordingLogger()
    monkeypatch.setattr(submission_module, "logger", recorder)
    monkeypatch.setattr(judge_module, "get_chat_client", lambda: _StubJudge())
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0, options=_OPTIONS)
    try:
        async with _client(monkeypatch, db, tmp_path) as client:
            resp = await _submit(client, seed, quiz_id, "我选第二个", option_index=1)

        assert resp.status_code == 200, resp.text
        events = [kwargs for event, kwargs in recorder.events if event == "quiz_option_index_used"]
        assert len(events) == 1, recorder.names()
        assert events[0]["option_index"] == 1
    finally:
        await cleanup_user(db, seed["user"])


# --------------------------------------------------------------------------
# #19 缺省回退：只传文字，与改造前一致
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_without_option_index_the_text_is_still_compared(db, monkeypatch, tmp_path):
    """#19：老客户端只传 `user_answer`（带 `B.` 前缀）→ 与改造前结果一致。

    走回退分支（`normalize_answer` 会剥掉行首选项前缀），不能因为加了下标就
    把这条路弄丢。
    """
    seed = await _seed(db)
    quiz_id = await _add_quiz(db, set_id=seed["set_id"], slot=0, options=_OPTIONS)
    monkeypatch.setattr(judge_module, "get_chat_client", lambda: _StubJudge())
    try:
        async with _client(monkeypatch, db, tmp_path) as client:
            right = await _submit(client, seed, quiz_id, _OPTIONS[1])
            prefixed = await _submit(client, seed, quiz_id, "B. 20%")
            wrong = await _submit(client, seed, quiz_id, _OPTIONS[0])

        assert right.json()["is_correct"] is True
        assert prefixed.json()["is_correct"] is True, prefixed.text
        assert wrong.json()["is_correct"] is False
        # 回退分支不动 user_answer：用户写的什么就存什么
        rows = await _rows(db, seed["user"])
        assert [row["user_answer"] for row in rows] == [_OPTIONS[1], "B. 20%", _OPTIONS[0]]
    finally:
        await cleanup_user(db, seed["user"])
