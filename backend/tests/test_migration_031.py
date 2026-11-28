"""迁移 031：`messages.file_ids` 加列 + 删 `user_quiz_history.judge_confidence`。

钉两件事：

1. **加列幂等**：`ADD COLUMN IF NOT EXISTS`，连跑两次第二次 `column_added=False`，
   列可空（老行没有范围概念，不回填）。
2. **死字段真的没了**：`judge_confidence` 在 024 建的，代码里只有 `models.py` 那一行
   定义、没有任何读写。用户口径是「不做分数，只看对错」，所以 031 把它删掉；
   `models.py` 里那一行也同批删掉——否则 ORM 的 INSERT 会带上一个不存在的列，
   下一次提交作答就 `UndefinedColumn`。

`judge_status` / `judge_reason` 是活的（判卷状态机与判卷理由），一行不动；
`migrations/024_judge_status.py` 是历史迁移，照原样冻结（它当初建这列是对的）。

用法（先备份，再执行）：
    cd backend
    .venv\\\\Scripts\\\\python.exe -m pytest tests/test_migration_031.py -v
"""

from __future__ import annotations

import importlib.util
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import text

from notebook_test_utils import (
    cleanup_user,
    db_available,
    fetch_all,
    fetch_scalar,
    unique_user,
)
from services.notebook_service import NotebookService
from services.quiz_set_service import QuizSetService

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not db_available(), reason="需要真实 PostgreSQL（JSONB 与删列要看真 schema）"
    ),
]


def _load_migration():
    """按文件路径加载迁移模块（migrations/ 不是包，文件名以数字开头，不能 import）。"""
    backend_root = Path(__file__).resolve().parents[1]
    name = "migration_031_message_file_scope"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, backend_root / "migrations" / "031_message_file_scope.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


async def _column_exists(db, table: str, column: str) -> bool:
    """列在不在：`fetch_scalar` 用的是 scalar_one()，查不到会抛，这里要的是「没有」。"""
    rows = await fetch_all(
        db,
        "SELECT 1 AS found FROM information_schema.columns"
        " WHERE table_name = :table AND column_name = :column",
        {"table": table, "column": column},
    )
    return len(rows) > 0


async def _is_nullable(db, table: str, column: str) -> bool:
    value = await fetch_scalar(
        db,
        "SELECT is_nullable FROM information_schema.columns"
        " WHERE table_name = :table AND column_name = :column",
        {"table": table, "column": column},
    )
    return value == "YES"


async def _drop_message_file_ids(db) -> None:
    """把列拿掉，好让 `apply()` 走一次「真的加列」的分支。

    与 030 的 `DROP NOT NULL` 同一个理由：只跑已经迁移过的库，永远证明不了
    「加列那一条路径是通的」。这一列对老行全是 `NULL`，拿掉再建回来不丢语义。
    """
    async with db() as session:
        await session.execute(text("ALTER TABLE messages DROP COLUMN IF EXISTS file_ids"))
        await session.commit()


@pytest.mark.asyncio
async def test_adds_the_column_and_runs_twice_without_error(db):
    """验收 7：031 连跑两次无报错；第一次真的加列，第二次 no-op。"""
    try:
        await _drop_message_file_ids(db)

        first = await _load_migration().apply(db)
        second = await _load_migration().apply(db)

        assert first.executed is True
        assert first.column_added is True
        assert second.column_added is False
        # 可空：老行没有范围概念，不回填也不该被 NOT NULL 拦住
        assert await _column_exists(db, "messages", "file_ids") is True
        assert await _is_nullable(db, "messages", "file_ids") is True
        # 第二次跑判决删列也是 no-op（第一次已经删掉了）
        assert second.judge_confidence_dropped is False
    finally:
        # 无论如何把列留成「已迁移」的样子：后面所有用例都假设它在
        await _load_migration().apply(db)


@pytest.mark.asyncio
async def test_drops_the_dead_judge_confidence_column(db):
    """验收 9：`user_quiz_history` 没有 `judge_confidence`，且写一条历史行照常成功。

    断言「表里没有这一列」还不够：真正的风险是 `models.py` 里还留着那一行，
    ORM 的 INSERT 会带上它。所以再走一次 ORM 写入，那才是应用真正的写形状。
    """
    from storage.models import UserQuizHistory

    assert await _column_exists(db, "user_quiz_history", "judge_confidence") is False
    assert not hasattr(UserQuizHistory, "judge_confidence")
    # 活的判卷列一个不少
    assert await _column_exists(db, "user_quiz_history", "judge_status") is True
    assert await _column_exists(db, "user_quiz_history", "judge_reason") is True

    user = unique_user("t_m031")
    try:
        notebook = await NotebookService(session_factory=db).create(
            user_id=user, title="迁移 031"
        )
        notebook_id = notebook["notebook_id"]
        set_id = (
            await QuizSetService(session_factory=db).create(
                notebook_id=notebook_id, user_id=user, requested_count=1
            )
        )["id"]
        quiz_id = uuid.uuid4()
        async with db() as session:
            await session.execute(
                text(
                    "INSERT INTO quizzes "
                    "(id, set_id, slot, question, correct_answer, quiz_type, "
                    " created_at, updated_at) "
                    "VALUES (:id, :set_id, 0, '这一列删了以后还写得进去吗', '答', "
                    "        'fill_blank', now(), now())"
                ),
                {"id": quiz_id, "set_id": uuid.UUID(set_id)},
            )
            session.add(
                UserQuizHistory(
                    quiz_id=quiz_id,
                    set_id=uuid.UUID(set_id),
                    user_id=user,
                    notebook_id=uuid.UUID(notebook_id),
                    user_answer="答",
                    correct_answer="答",
                    is_correct=True,
                    time_spent_seconds=1,
                    attempt_number=1,
                    created_at=datetime.now(timezone.utc),
                )
            )
            await session.commit()

        written = await fetch_scalar(
            db,
            "SELECT count(*) FROM user_quiz_history WHERE user_id = :user_id",
            {"user_id": user},
        )
        assert written == 1
    finally:
        await cleanup_user(db, user)
