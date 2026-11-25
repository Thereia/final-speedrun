"""复盘调度：什么时候复盘、喂哪段窗口、游标推到哪。

两个触发点都只叫一声，真正的活跑在后台任务里（不阻塞 SSE / 接口响应）：

    on_turn_completed(user_id, notebook_id)     回答落库后
    maybe_review_on_open(user_id, notebook_id)  打开笔记本时

到期条件：本笔记本里、游标之后的 ``role='user'`` 消息 ≥ 6 条。两个触发点共用
同一条规则——打开笔记本只是比回答落库多一次「补做」的机会，不引入第二套口径。

窗口：游标之后的消息按 (created_at, id) 升序，字符预算 8000（至少喂一条，
否则一条长消息就能让窗口永远空转）。游标只推进到**实际喂入**的最后一条：
被预算挤掉的消息下一轮还会被复盘，不能算作已经看过。

并发：每本笔记本一把 ``asyncio.Lock``。同一本并发触发时后到者等锁，拿到锁后
重新读游标——通常已经没活儿，直接退出。失败只记日志，不上抛。

**锁的作用域只有单进程**：锁表是进程内字典，多 worker / 多实例部署时两个进程
各有一把锁、互不阻塞，可能同时对同一本复盘。真正跨进程的互斥要靠 DB 侧 CAS——
``PreferenceStore.commit`` 的 ``WHERE version = :expected`` 就是那道闸：输的那个
返回 False，游标不推进。所以这里的锁只是省掉同进程里的重复 LLM 调用，不是正确性
的唯一保证，也**不要**为了「清理锁表」引入弱引用/定期清扫的复杂度。

锁的生命周期：第一次触发某本笔记本时创建，随进程存活；数量上界 = 进程生命周期
内打开过的笔记本数，单进程可忽略。任务结束只从 ``_tasks`` 移除引用，锁保留——
删掉再建会在「旧任务刚释放、新任务刚建锁」之间出现两把锁并存的窗口。
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone

import structlog
from sqlalchemy import text

from preferences.reviewer import PreferenceReviewer
from preferences.store import PreferenceCursor, PreferenceStore
from storage.database import get_session

logger = structlog.get_logger()

# 到期门槛：游标之后至少这么多条 user 消息才值得调一次模型
MIN_USER_MESSAGES = 6

# 单次复盘喂入的字符预算（不是 token：复盘对长窗口不敏感，但上游 prompt
# 仍要有个上限）
WINDOW_CHAR_BUDGET = 8000


def _key(created_at: datetime, message_id) -> tuple[datetime, str]:
    """(created_at, id) 的排序键；naive 一律按 UTC 解释再比较。

    messages.created_at 是 naive UTC，游标列是 timestamptz（读出来带时区）。
    不统一就会在「同一个时刻」上比出 8 小时差。
    """
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    else:
        created_at = created_at.astimezone(timezone.utc)
    return (created_at, str(message_id))


def _budgeted_window(messages: list[dict]) -> list[dict]:
    """从最早往最晚取，直到超出字符预算；第一条无条件保留。"""
    window: list[dict] = []
    used = 0
    for message in messages:
        cost = len(message.get("content") or "")
        if window and used + cost > WINDOW_CHAR_BUDGET:
            break
        window.append(message)
        used += cost
    return window


class ReviewWindowReader:
    """读取游标之后的窗口消息（真实 PostgreSQL 实现）。"""

    def __init__(self, session_factory=get_session) -> None:
        self._session = session_factory

    async def messages_after(
        self, user_id: str, notebook_id: str, cursor: PreferenceCursor | None
    ) -> list[dict]:
        """游标之后的全部消息，按 (created_at, id) 升序。

        SQL 里同时限定 user_id：范围即归属，不能只靠调用方已经校验过。
        游标过滤放在 Python 里做——两列时间类型不同（timestamp vs timestamptz），
        在 SQL 里比较要各自转换，容易写成「差 8 小时」的隐性 bug。
        """
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT m.id, m.role, m.content, m.created_at "
                        "FROM messages m "
                        "JOIN notebooks n ON n.id = m.notebook_id "
                        "WHERE m.notebook_id = :nid AND n.user_id = :uid "
                        "ORDER BY m.created_at, m.id"
                    ),
                    {"nid": uuid.UUID(str(notebook_id)), "uid": user_id},
                )
            ).mappings().all()

        messages = [
            {
                "id": str(row["id"]),
                "role": row["role"],
                "content": row["content"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]
        if cursor is None:
            return messages

        bound = _key(cursor.created_at, cursor.message_id)
        return [
            message
            for message in messages
            if _key(message["created_at"], message["id"]) > bound
        ]


class ReviewScheduler:
    """偏好复盘调度器。

    store / reviewer / reader 都可注入；生产用默认单例 ``preference_scheduler``。
    """

    def __init__(
        self,
        store: PreferenceStore | None = None,
        reviewer: PreferenceReviewer | None = None,
        reader: ReviewWindowReader | None = None,
    ) -> None:
        self._store = store or PreferenceStore()
        self._reviewer = reviewer or PreferenceReviewer()
        self._reader = reader or ReviewWindowReader()
        self._locks: dict[str, asyncio.Lock] = {}
        self._tasks: set[asyncio.Task] = set()

    # ------------------------------------------------------------------
    # 触发点：只排后台任务，不阻塞调用方
    # ------------------------------------------------------------------

    def on_turn_completed(
        self, user_id: str, notebook_id: str
    ) -> asyncio.Task | None:
        """回答落库之后叫一声；返回的任务只给测试等待，调用方不必 await。"""
        return self._spawn(user_id, notebook_id)

    def maybe_review_on_open(
        self, user_id: str, notebook_id: str
    ) -> asyncio.Task | None:
        """打开笔记本时叫一声（补做回答落库那次没到期的复盘）。"""
        return self._spawn(user_id, notebook_id)

    def _spawn(self, user_id: str, notebook_id: str) -> asyncio.Task | None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # 不在事件循环里（脚本 / 同步测试）：没有地方跑任务
            logger.warning(
                "prefs_review_no_loop", user_id=user_id, notebook_id=str(notebook_id)
            )
            return None

        lock = self._locks.setdefault(str(notebook_id), asyncio.Lock())
        task = loop.create_task(self._review_when_due(user_id, notebook_id, lock))
        # 持有引用直到任务结束：否则任务可能被垃圾回收提前取消
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _review_when_due(
        self, user_id: str, notebook_id: str, lock: asyncio.Lock
    ) -> None:
        try:
            async with lock:
                await self._review_if_due(user_id, notebook_id)
        except Exception as exc:  # 后台任务失败只记日志，不影响对话
            logger.warning(
                "prefs_review_failed",
                error=str(exc),
                user_id=user_id,
                notebook_id=str(notebook_id),
            )

    # ------------------------------------------------------------------
    # 真正的一次复盘
    # ------------------------------------------------------------------

    async def _review_if_due(self, user_id: str, notebook_id: str) -> None:
        cursor = await self._store.cursor(user_id, notebook_id)
        messages = await self._reader.messages_after(user_id, notebook_id, cursor)

        user_messages = sum(1 for m in messages if m.get("role") == "user")
        if user_messages < MIN_USER_MESSAGES:
            return

        window = _budgeted_window(messages)
        if not window:
            return

        current = await self._store.load(user_id)
        # 复盘是一次阻塞的模型调用：扔线程池，别卡事件循环
        reviewed = await asyncio.to_thread(
            self._reviewer.review,
            current,
            window,
            session_id=f"prefs-review:{notebook_id}",
        )
        if reviewed is None:
            return

        last = window[-1]
        committed = await self._store.commit(
            user_id,
            notebook_id,
            reviewed,
            last["id"],
            last["created_at"],
        )
        logger.info(
            "prefs_review_finished",
            user_id=user_id,
            notebook_id=str(notebook_id),
            fed=len(window),
            committed=committed,
        )


# 进程级单例：三个依赖都无状态，可安全复用
preference_scheduler = ReviewScheduler()
