"""一次性验收探针：杀进程（§8.3）的替身，不占端口、不碰真实 LLM。

做法与 §8.3 同构：子进程认领一张卡、写进去 2 道题，然后 `os._exit(9)` —— 不给
终态、不释放租约，与 `Stop-Process -Force` 效果相同。父进程模拟「重启」：等租约
过期 → 收敛回收 → 派发 → 补满剩下 3 个位置，然后跑不变量 SQL。

用法：python _kill9_probe.py            # 父进程
      python _kill9_probe.py <set_id>  # 子进程（被父进程调起）
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND_ROOT))
sys.path.insert(0, str(BACKEND_ROOT / "tests"))

from sqlalchemy import text  # noqa: E402

from notebook_test_utils import cleanup_user, fetch_all, fetch_scalar, unique_user  # noqa: E402
from services.notebook_service import NotebookService  # noqa: E402
from services.quiz_set_service import QuizSetService  # noqa: E402
from storage.database import get_session  # noqa: E402
from tests.test_quiz_slot import _StubGeneration, _violations  # noqa: E402
from workers.quiz_generation_worker import QuizGenerationWorker  # noqa: E402

LEASE_SECONDS = 3


async def _insert(set_id: str, slot: int, question: str) -> None:
    async with get_session() as session:
        await session.execute(
            text(
                """
                INSERT INTO quizzes (id, set_id, slot, question, correct_answer, difficulty)
                VALUES (:id, :set_id, :slot, :q, '答案', 'medium')
                """
            ),
            {
                "id": uuid.uuid4(),
                "set_id": uuid.UUID(set_id),
                "slot": slot,
                "q": question,
            },
        )
        await session.commit()


async def _child(set_id: str) -> None:
    """认领 → 写两道题 → 硬杀。"""
    sets = QuizSetService()
    claim = await sets.claim(
        set_id, owner="probe:child:dead", lease_seconds=LEASE_SECONDS, auto_retry_limit=1
    )
    assert claim is not None, "子进程没抢到卡"
    await _insert(set_id, 0, "崩溃前写好的第 1 题")
    await _insert(set_id, 1, "崩溃前写好的第 2 题")
    print(f"child: 已写 2 道题（token={claim['lease_token']}），现在硬杀自己")
    sys.stdout.flush()
    os._exit(9)  # 不给终态、不释放租约


async def _parent() -> None:
    user = unique_user("t_kill9")
    async with get_session() as session:
        from storage.models import Notebook  # noqa: F401  （只为确认模型可导入）

        notebook_id = (await NotebookService().create(user_id=user, title="杀进程"))[
            "notebook_id"
        ]
    sets = QuizSetService()
    created = await sets.create(
        notebook_id=notebook_id,
        user_id=user,
        requested_count=5,
        difficulty="easy",
    )
    set_id = created["id"]

    child = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), set_id],
        capture_output=True,
        text=True,
        cwd=str(BACKEND_ROOT),
    )
    print("child exit:", child.returncode)
    print(child.stdout.strip())
    assert child.returncode == 9, child.stderr[-2000:]

    async def _state() -> tuple:
        row = (
            await fetch_all(
                get_session,
                "SELECT status, lease_token, generated_count, "
                "(SELECT count(*) FROM quizzes q WHERE q.set_id = s.id) AS rows "
                "FROM quiz_sets s WHERE s.id = :id",
                {"id": uuid.UUID(set_id)},
            )
        )[0]
        return (
            row["status"],
            row["lease_token"],
            row["generated_count"],
            row["rows"],
        )

    print("重启后（租约未过期）:", await _state())
    assert await _state() == ("running", 1, 0, 2), "崩溃现场与预期不符"

    await asyncio.sleep(LEASE_SECONDS + 1)
    worker = QuizGenerationWorker(
        sets=sets,
        generation=_StubGeneration(get_session),
        lease_seconds=LEASE_SECONDS,
    )
    await worker.reconcile_once()
    print("第一轮收敛后:", await _state())

    # 回收带 30/60/90s 退避（这里 lease=3s，退避是 1s）：派发循环每 poll 一轮才会捡它
    for _ in range(40):
        await worker.process_quiz_set(set_id)
        if (await _state())[0] != "pending":
            break
        await asyncio.sleep(0.25)
    print("补满之后:", await _state())
    assert await _state() == ("completed", 2, 5, 5), "补满后的终态不对"
    violations = await _violations(get_session, user)
    print("不变量 SQL 违规行数:", len(violations))
    assert violations == []

    # 再点一次「补全」：位置全满，不该多出任何题（连点/重复排期的形状）
    await worker.process_quiz_set(set_id)
    state = await _state()
    print("再排期一次之后:", state)
    assert state[3] == 5

    await cleanup_user(get_session, user)
    print("OK：崩溃窗口没有多出题，终态 completed，COUNT=5")


async def _reset_lease_token() -> None:
    """兼容分支：无。"""


if __name__ == "__main__":
    if len(sys.argv) > 1:
        asyncio.run(_child(sys.argv[1]))
    else:
        asyncio.run(_parent())
