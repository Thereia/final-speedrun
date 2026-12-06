"""P2 缺陷①的验收（真链路验证 `docs/archive/reports/p2-byquestion-verify.txt` 查出来的）。

==  ==========================================================================
①   文字密的页：8000 的预算被思考吃光 → 这一页读不出字 → 整卷不落结论；
    预算 16000 才切得出题（真卷实测 reasoning_tokens=6565 + 正文 1033）
==  ==========================================================================

②③④（按题出题 0 道退回页路径 / 补缺额名额空转 / 试卷卡文案）在 S5 随试卷出题路径
一起删掉了：出题只剩课件一条路，那三条钉的行为已经不存在。切题链路一条没改，所以 ①
仍在。

模型一律打桩：`ScriptedVision`（视觉切题），不调真模型。
"""

from __future__ import annotations

import pytest

from exam_test_utils import (
    CANNED_PAGE_1,
    ScriptedVision,
    StubRenderer,
    install_vision,
    seed_exam_file,
    vision_settings,
)
from notebook_test_utils import (
    cleanup_user,
    make_db,
    requires_db,
    unique_user,
)

pytestmark = pytest.mark.integration

# 一页「文字密」的卷面要多少预算：真卷 `9942df26` 第 2 页实测 6565（思考）+ 1033（正文）
DENSE_PAGE_TOKENS = 16000


async def _notebook(db, user: str, title: str = "P2 缺陷") -> str:
    from modules.notebook.service import NotebookService

    return (
        await NotebookService(session_factory=db).create(user_id=user, title=title)
    )["notebook_id"]


# ==========================================================================
# ① 每页预算：8000 装不下「思考 + 正文」
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_dense_page_needs_the_16000_budget(monkeypatch):
    """①：真卷 `9942df26` 第 2、3 页在 8000 下 4 次尝试全空正文，16000 才读出字。

    替身按「预算够不够」决定回空正文还是回题：8000 那条分支就是库里的真现象
    （`finish_reason=length` + 正文 None → 「视觉返回空正文」→ 这一页 failed →
    整卷不落结论，永久退回按页）。所以这条用例的红绿直接钉住常量值。
    """
    from modules.exam import vision as exam_vision
    from modules.exam.split import ExamSplitService

    user = unique_user("t_p2fx_dense")
    async with make_db() as db:
        try:
            vision_settings(monkeypatch)
            client = ScriptedVision()
            # 预算不够 → 正文被思考吃光（空串）；够 → 正常切出 3 道题
            client.script[1] = lambda _page: (
                "" if client.budgets[-1] < DENSE_PAGE_TOKENS else CANNED_PAGE_1
            )
            install_vision(monkeypatch, client)
            notebook_id = await _notebook(db, user)
            file_id = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=1
            )

            layout = await ExamSplitService(
                session_factory=db, renderer=StubRenderer(1)
            ).ensure_split(file_id=file_id)

            assert client.budgets, "一次视觉调用都没发"
            assert client.budgets[0] == exam_vision.PAGE_MAX_TOKENS
            assert exam_vision.PAGE_MAX_TOKENS >= DENSE_PAGE_TOKENS, (
                f"预算 {exam_vision.PAGE_MAX_TOKENS} 装不下这一页的思考 + 正文"
            )
            assert layout == "by_question", (
                f"预算 {client.budgets[0]} 下第 1 页读不出字"
                "（真实卷同参数 4 次尝试全空正文）"
            )
        finally:
            await cleanup_user(db, user)
