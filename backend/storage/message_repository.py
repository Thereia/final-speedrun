"""messages / generation_runs 的 SQL 唯一出处。

原来这些语句全在 ``services/chat_service.py`` 的 ``ChatRepository`` 里；搬到这里
之后，service 只开事务、整形参数、记日志，不再出现一行 SQL 文本。``recent_turns``
是从 ``services/quiz_generation_service.py`` 搬过来的（出题前要知道「最近在学什么」）：
同一张表的读只有一个出处，出题侧不另写一份。

事务边界仍由调用方掌握：每个方法第一个参数收 ``session``，仓库层不 open session、
不 commit。理由是这一轮对话有两条**必须分开**的边界：``write_turn`` 里「提问 + 回答
+ notebooks.last_message_at」要么全在要么全不在（取消时写「已中断」也走同一个方法，
所以它不能是三条独立事务）；而 ``record_run`` 是另一条独立事务——运行记录是度量，
写失败不该把一轮已经成功的回答变成错误（ADR-002 §二.6）。仓库层替调用方开事务，
这两种粒度就都表达不出来。

方言：jsonb 强转、uuid 数组参数、``::text`` 一律走 ``storage.dialect``（约定见该模块
docstring），本模块不手写 ``CAST(... AS jsonb)`` / ``ANY(CAST(... AS uuid[]))`` /
``::``。**没有**需要原样保留的 PG 专有构造：每条语句在两种方言下的写法都由
``dialect`` 片段给出，换方言不用回到这里逐条找。

列语义（读写两侧都只认一种写法）：
- ``file_ids``：NULL = 本轮不限定检索范围（= 全部已启用资料）。空数组不写，
  「全部」在库里只有 NULL 一种写法，读侧才只需要判一个值。
- ``status`` / ``error_code``：消息终态与失败原因码（migration 008）。提问行不显式
  写 status，靠列默认值落成 'ok'——失败的是回答，不是提问。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from typing import Sequence

from sqlalchemy import text

from storage import dialect


def _json(value) -> str:
    """JSONB 列用 ``CAST(:param AS jsonb)`` 写入，参数得先是字符串。"""
    return json.dumps(value, ensure_ascii=False)


class MessageRepository:
    """messages / generation_runs（以及对话侧对 notebooks 的那一处写）的 SQL 仓库。

    方法名是领域操作（``write_turn`` / ``load_history`` / ``record_run``），不是
    「一条语句一个方法」的翻译层：一轮对话的五个写入必须按顺序落在同一个事务里，
    拆成五个方法只会让「顺序」这条约束无处安放。
    """

    # ------------------------------------------------------------------
    # 读
    # ------------------------------------------------------------------

    async def eligible_file_ids(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        user_id: str,
        file_ids: Sequence[uuid.UUID],
    ) -> list[str]:
        """这些 id 里「本笔记本、本用户、已启用」的那几份（其余由调用方判 404）。

        归属写在 SQL 里而不是查完再比：``notebook_files JOIN files JOIN notebooks``
        三处都带 user_id，与检索侧「范围即归属」同一口径。调用方已把非 UUID 的 id
        剔掉——那本来就该是 404，不该让 uuid[] 的强转炸成 500。
        """
        rows = (
            await session.execute(
                text(
                    f"SELECT {dialect.cast('nf.file_id', 'text')} AS file_id "
                    "FROM notebook_files nf "
                    "JOIN files f ON f.id = nf.file_id "
                    "JOIN notebooks n ON n.id = nf.notebook_id "
                    "WHERE nf.notebook_id = :nid "
                    "  AND n.user_id = :user_id "
                    "  AND f.user_id = :user_id "
                    "  AND nf.is_enabled "
                    f"  AND {dialect.any_list('nf.file_id', ':file_ids', cast='uuid')}"
                ),
                {
                    "nid": notebook_id,
                    "user_id": user_id,
                    "file_ids": dialect.any_param(file_ids),
                },
            )
        ).scalars().all()
        return [str(row) for row in rows]

    async def load_history(self, session, notebook_id: uuid.UUID) -> list[dict]:
        """本笔记本的全部消息行，按 ``(created_at, id)`` 升序。

        一并带出 sources / stages / selected_tools：历史面板要展示「这条回答引用了
        哪些切片、经过哪些阶段、选了哪些工具」，而喂模型的那一侧只取 content，
        多带几个字段不影响 prompt。``file_ids``（迁移 031）是这条**提问**当时的检索
        范围，NULL = 全部。

        status / error_code（migration 008）**这里一条都不滤**：历史面板要看到失败
        的半截回答，重新生成要靠「库里最后一条 user / assistant」定位。「哪条能喂回
        模型」由调用方的 select_for_model 判，两件事别混。

        ``ORDER BY created_at, id`` 是契约：写入侧靠「回答晚 1 微秒」把同一事务里的
        两行钉出先后（见 ``write_turn``），排序口径变了那条就白钉了。
        """
        rows = (
            await session.execute(
                text(
                    "SELECT role, content, sources, stages, selected_tools, "
                    "file_ids, status, error_code, created_at FROM messages "
                    "WHERE notebook_id = :nid ORDER BY created_at, id"
                ),
                {"nid": notebook_id},
            )
        ).mappings().all()
        return [dict(row) for row in rows]

    async def notebook_messages_for_owner(
        self, session, *, notebook_id: uuid.UUID, user_id: str
    ) -> list[dict]:
        """本笔记本里、归属这个用户的全部消息，按 ``(created_at, id)`` 升序。

        与 ``load_history`` 的差别只有一个：这里在 SQL 里 join ``notebooks`` 再比
        ``n.user_id``。读它的是偏好复盘——后台任务没有「当前用户」上下文，范围即归属，
        不能只靠调用方已经校验过（同一本笔记本的历史面板与复盘窗口因此是两个入口，
        不是两套口径）。

        只取 ``id`` / ``role`` / ``content`` / ``created_at``：复盘喂给模型的窗口只要这
        四列，``sources`` / ``stages`` 那一坨不进 prompt，多取一列就多一份内存。
        """
        rows = (
            (
                await session.execute(
                    text(
                        "SELECT m.id, m.role, m.content, m.created_at "
                        "FROM messages m "
                        "JOIN notebooks n ON n.id = m.notebook_id "
                        "WHERE m.notebook_id = :nid AND n.user_id = :uid "
                        "ORDER BY m.created_at, m.id"
                    ),
                    {"nid": notebook_id, "uid": user_id},
                )
            )
            .mappings()
            .all()
        )
        return [dict(row) for row in rows]

    async def recent_turns(
        self, session, *, notebook_id: uuid.UUID, status: str, limit: int
    ) -> list[dict]:
        """本笔记本最近 `limit` 条消息，新→旧，只取三列。

        读它的是「学生最近在学什么」那一步（喂给出题提炼的上下文）：只要角色、正文与
        选过的工具，`sources` / `stages` 那一坨不进 prompt。`status` 由调用方给（只喂
        已经成功的那几轮），`LIMIT` 在 SQL 里——先全取回来再切片，等于为了最后几条把整
        本笔记本的历史读进内存。

        `ORDER BY created_at DESC, id DESC` 与 `load_history` 的升序是同一组键的两端：
        id 决胜，同一事务里连写的两行（时间戳只差微秒甚至相同）顺序才不会随机。
        """
        rows = (
            (
                await session.execute(
                    text(
                        "SELECT role, content, selected_tools "
                        "FROM messages "
                        "WHERE notebook_id = :notebook_id AND status = :status "
                        "ORDER BY created_at DESC, id DESC "
                        "LIMIT :limit"
                    ),
                    {"notebook_id": notebook_id, "status": status, "limit": int(limit)},
                )
            )
            .mappings()
            .all()
        )
        return [dict(row) for row in rows]

    async def file_index(self, session, notebook_id: uuid.UUID) -> list[dict]:
        """笔记本内文件 ``(original_filename, file_id)``，按加入时间升序。

        读历史时「按文件名把失效的 file_id 找回来」的底表。同名文件取**最后上传**
        的那份，所以顺序必须由 SQL 给（``ORDER BY nf.added_at``），不是插入顺序。
        """
        rows = (
            await session.execute(
                text(
                    "SELECT f.original_filename AS name, nf.file_id "
                    "FROM notebook_files nf JOIN files f ON f.id = nf.file_id "
                    "WHERE nf.notebook_id = :nid ORDER BY nf.added_at"
                ),
                {"nid": notebook_id},
            )
        ).mappings().all()
        return [dict(row) for row in rows]

    # ------------------------------------------------------------------
    # 写
    # ------------------------------------------------------------------

    async def write_turn(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        answer: str,
        user_message: str | None,
        user_file_ids: list[str] | None,
        sources: list[dict] | None,
        stages: list[str] | None,
        selected_tools: list[str] | None,
        replace_last_assistant: bool,
        status: str,
        error_code: str | None,
        now: datetime,
    ) -> None:
        """把整轮问答一次写进库，并把 ``notebooks.last_message_at`` 推到本轮。

        五种写入按固定顺序走同一个 session（调用方的事务），一次调用最多四条——
        提问与「改范围」互斥：
        提问 → 落本轮的检索范围 → 删末尾旧回答 → 写回答 → 推 last_message_at。
        顺序不能换：``replace_last_assistant`` 删的是「库里末尾那条 assistant」，
        必须在新回答插进去之前定位。

        **不建笔记本行**：笔记本由 POST /notebooks 显式创建。写的这一行挂不到任何
        笔记本时由外键直接报错——那说明调用方拿了个不存在的 notebook_id，属于 bug，
        不该静默建出一个孤儿。

        ``user_message=None`` 表示本轮不新增提问（重新生成时提问已经在库里）：这时
        走 UPDATE 把这一轮的检索范围落到**库里那条提问**上，用户改了勾选再重跑，
        刷新后才不会退回旧值。``replace_last_assistant=True`` 时先删末尾旧回答再写新的，
        删除与写入在同一个事务里。

        提问与回答必须能排出先后。``created_at`` 的精度只到微秒，同一事务里连续两次
        ``utcnow()`` 极易拿到同一个值；而 ``load_history`` 按 ``(created_at, id)`` 排序，
        id 又是随机 UUID——时间戳相同时顺序就是随机的，历史里会出现「回答排在提问
        前面」。所以回答行显式取 ``now + 1 微秒``，顺序才钉死。

        时间**由调用方传入**（主机钟），不用 SQL 的 ``now()``（库钟），理由见
        ``touch_last_message_at``。
        """
        assistant_at = now + timedelta(microseconds=1)

        if user_message is not None:
            # 用户消息：sources / stages / selected_tools 对本行无意义，明确写 NULL；
            # file_ids 是这一行**唯一**有意义的上下文列（迁移 031）
            await session.execute(
                text(
                    "INSERT INTO messages "
                    "(id, notebook_id, role, content, sources, stages, "
                    "selected_tools, file_ids, created_at) "
                    "VALUES (:id, :nid, 'user', :content, NULL, NULL, NULL, "
                    f"{dialect.cast(':file_ids', 'json')}, :now)"
                ),
                {
                    "id": uuid.uuid4(),
                    "nid": notebook_id,
                    "content": user_message,
                    # None 直接进强转就是 NULL：不写 `[]`，「全部」只有一种写法
                    "file_ids": (
                        _json(user_file_ids) if user_file_ids is not None else None
                    ),
                    "now": now,
                },
            )
        else:
            # 重新生成：不新增提问，但这一轮用的范围要落到**库里那条提问**上
            await session.execute(
                text(
                    "UPDATE messages SET file_ids = "
                    f"{dialect.cast(':file_ids', 'json')} "
                    "WHERE id = ("
                    "SELECT id FROM messages WHERE notebook_id = :nid "
                    "AND role = 'user' "
                    "ORDER BY created_at DESC, id DESC LIMIT 1)"
                ),
                {
                    "nid": notebook_id,
                    "file_ids": (
                        _json(user_file_ids) if user_file_ids is not None else None
                    ),
                },
            )

        if replace_last_assistant:
            await session.execute(
                text(
                    "DELETE FROM messages WHERE id = ("
                    "SELECT id FROM messages WHERE notebook_id = :nid "
                    "AND role = 'assistant' "
                    "ORDER BY created_at DESC, id DESC LIMIT 1)"
                ),
                {"nid": notebook_id},
            )

        await session.execute(
            text(
                "INSERT INTO messages "
                "(id, notebook_id, role, content, sources, stages, "
                "selected_tools, status, error_code, created_at) "
                "VALUES (:id, :nid, 'assistant', :content, "
                f"{dialect.cast(':sources', 'json')}, "
                f"{dialect.cast(':stages', 'json')}, "
                f"{dialect.cast(':selected_tools', 'json')}, "
                ":status, :error_code, :now)"
            ),
            {
                "id": uuid.uuid4(),
                "nid": notebook_id,
                "content": answer,
                "sources": _json(sources) if sources is not None else None,
                "stages": _json(stages) if stages is not None else None,
                "selected_tools": (
                    _json(selected_tools) if selected_tools is not None else None
                ),
                "status": status,
                "error_code": error_code,
                "now": assistant_at,
            },
        )

        # last_message_at 用助手消息的时间：列表排序要的正是「最后一次对话」
        await self.touch_last_message_at(
            session, notebook_id=notebook_id, now=assistant_at
        )

    async def touch_last_message_at(
        self, session, *, notebook_id: uuid.UUID, now: datetime
    ) -> None:
        """把 ``notebooks.last_message_at`` 推到这一刻。

        只写这一列，**刻意不动 updated_at**：后者是文件/标题的活跃度，聊天不该把它
        顶起来。列表排序键是 ``COALESCE(last_message_at, updated_at)``，两个时间戳在
        同一个排序键里比大小，所以写它们的时间必须来自同一个钟——一律用调用方传进来
        的主机时间（``datetime.utcnow()``），不用 SQL 的 ``now()``（那是库钟）。实测
        两把钟差 0.48s 时，刚改名的笔记本真的排到了聊过天的前面
        （见 ``storage/notebook_repository.py`` 的同名说明）。
        """
        await session.execute(
            text("UPDATE notebooks SET last_message_at = :now WHERE id = :nid"),
            {"now": now, "nid": notebook_id},
        )

    async def record_run(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        status: str,
        error_code: str | None,
        attempt_no: int,
        step_count: int,
        message_id: uuid.UUID | None,
        first_token_ms: int | None,
        total_ms: int | None,
        frame_count: int | None,
        now: datetime,
    ) -> None:
        """写一条生成终态记录（generation_runs，ADR-002 §二.6）。

        **只写终态**（completed / failed / interrupted），从不预写 running：没有
        running 行就没有「重启后永远活着的假行」，因此不需要心跳、不需要扫描器、
        不需要启动恢复。

        message_id 可空：重新生成失败只写 run、没有对应消息行；成功轮的消息 id 由
        ``write_turn`` 内部生成且不回传，这一片先写 NULL（已记为不一致项）。

        notebook_id 有外键（ON DELETE CASCADE）：删笔记本时运行记录跟着走。

        created_at 显式给 UTC：列的 server_default ``now()`` 是服务器时区换算值，
        混用会差 8 小时。
        """
        await session.execute(
            text(
                "INSERT INTO generation_runs "
                "(id, notebook_id, message_id, status, error_code, "
                "attempt_no, step_count, first_token_ms, total_ms, frame_count, "
                "created_at) "
                "VALUES (:id, :nid, :mid, :status, :error_code, :attempt_no, "
                ":step_count, :first_token_ms, :total_ms, :frame_count, :now)"
            ),
            {
                "id": uuid.uuid4(),
                "nid": notebook_id,
                "mid": message_id,
                "status": status,
                "error_code": error_code,
                "attempt_no": attempt_no,
                "step_count": step_count,
                "first_token_ms": first_token_ms,
                "total_ms": total_ms,
                "frame_count": frame_count,
                "now": now,
            },
        )
