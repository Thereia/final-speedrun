"""对话用例编排。

一次对话要做哪几步，全部写在这里：

    笔记本归属校验 → 找/建会话 → 读历史（按 token 预算截断）→ 偏好学习
    → 跑 Agent 图 → 整轮一次入库 → 组装结果

api/chat.py 只剩 HTTP 适配（参数校验、身份注入、把结果编码成 JSON / SSE），
两个端点共用本模块，所以流式不是"第二份对话逻辑"——它只是同一个用例的另一种
呈现方式：

    run(turn)              一次性 JSON：把事件流收干，拼成 ChatResult
    prepare(turn)          归属校验 + 会话定位 + 历史加载（403/404 能在流打开前返回）
    stream_events(turn)    准备状态 + 转发帧（形状见 agent/events.py，执行见 agent/runner.py）

为什么不用 checkpointer
----------------------
图里不再有 MemorySaver（见 agent/graph.py）：上下文每轮从 messages 表重建后整段
喂进 `state["messages"]`。两边同时存会让 add_messages 把重建的历史当成新消息追加
（实测 2 条变 6 条）。所以「哪条历史进得了 prompt」只有这里一处决定。

落库时机：整轮结束时按终态写一次（ADR-002）
-------------------------------------------
会话 id 在 prepare 阶段就生成，但**不写库**（库里还查不到它）；conversations +
用户消息 + 助手消息由 write_turn 在一个事务里一次写完。成功与失败都在流结束后
写；取消（客户端断开）由执行器在 finally 里甩一个独立任务写「已中断」——消息
与运行记录都会留，用户可以重试。这段顺序（跑图 → 累积 → 落库 → 运行记录 →
done）在 agent/runner.py 的 TurnRunner 里，本模块只负责准备状态与转发帧。

成功轮在消息落库之后还会写一条 generation_runs 终态记录（write_run，另一个事务）：
首字耗时、整轮耗时、帧数。它是度量而不是回答的一部分，所以写失败时执行器只记
日志，不影响这一轮已经成功的回答。

旧实现是「用户消息开流前先落库、助手消息流结束后再写」，取消后会剩一条没人回答
的提问，用户刷新看到的就是「我生成的内容丢了」。因此**不要**把 write_turn 挪进
finally：那会让取消重新变成「写一半」。

上下文窗口：存全部，喂最近一段
------------------------------
所有消息都进表、一条不截断；喂模型时按 token 预算取最近一段，但至少保留
最近 4 条（2 轮）。参数在 config（CHAT_HISTORY_MAX_TOKENS / CHAT_HISTORY_MIN_MESSAGES）：
本网关首字延迟随 prompt 长度陡增，上下文大小直接影响用户等待。

「存全部」不等于「喂全部」：非 ok 的消息（failed / interrupted，见
storage/models.py 的 MESSAGE_STATUS_*）**不进 prompt**——半截回答会让模型
照着自己的半截话继续写。筛在 select_for_model，截断仍是 select_recent，
两件事分开：历史面板照旧显示失败的半截回答，只有喂模型的那一侧滤掉。

依赖注入
--------
graph / learner / repository / notebook_service 都由调用方传入（默认取进程级
单例）。api 层持有它们并把模块级对象传进来，测试替身才能从 api 那一侧整体换掉。
"""

import json
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import AsyncIterator, Iterable

import structlog
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import text

from agent.failures import ERROR_CODE_CANCELLED, error_code_for, failure_message
from agent.graph import graph as default_graph
from agent.runner import TurnOutcome, TurnRunner
from agent.state import AgentState
from config import get_settings
from exceptions import NotFoundException, ValidationError
from preferences.learner import PreferenceLearner
from services.notebook_service import NotebookService, notebook_service
from storage.database import get_session
from storage.models import (
    MESSAGE_STATUS_FAILED,
    MESSAGE_STATUS_INTERRUPTED,
    MESSAGE_STATUS_OK,
)

logger = structlog.get_logger()

# 进程级单例：都无状态（图没有 checkpointer；仓储只持有 session 工厂，构造时不连库），
# 可安全复用到整个进程生命周期
default_learner = PreferenceLearner()

# 会话标题长度：取首条用户消息的前 N 个字符，不额外调 LLM（ADR-001）
TITLE_MAX_CHARS = 20
FALLBACK_TITLE = "新对话"

# 每条消息除正文外的固定开销（role、分隔符、模板包装）按 4 token 估
MESSAGE_TOKEN_OVERHEAD = 4


@dataclass(frozen=True)
class ChatTurn:
    """一轮对话的输入。user_id 来自 JWT，不接受请求体里的身份。"""

    user_id: str
    notebook_id: str
    message: str
    learning_path: str = "C"
    conversation_id: str = ""  # 空 = 在本笔记本内新开会话
    # True = 重新生成上一条回答：message 被忽略，提问从库里取，末尾的 assistant 被替换
    regenerate: bool = False


@dataclass(frozen=True)
class PreparedTurn:
    """校验与历史加载之后的一轮对话。

    turn 里的 notebook_id / conversation_id 已规范化（都是标准 UUID 字符串），
    history 是已经按 token 预算截断、可以直接喂给图的那一段。

    is_new=True 表示 conversation_id 是本次刚生成的、库里还没有这个会话——
    prepare 只生成 id 不落库，真正的 INSERT 在整轮成功后的 write_turn 里。

    replace_last_assistant=True 表示本轮要替换库里末尾那条 assistant 消息
    （重新生成）；为 False 时 write_turn 只追加，不删任何行。
    """

    turn: ChatTurn
    notebook_id: str
    conversation_id: str
    history: list[dict]
    is_new: bool
    replace_last_assistant: bool = False


@dataclass(frozen=True)
class ChatResult:
    """一轮对话的结果：一次性 JSON 端点直接用它填响应体。"""

    conversation_id: str
    response: str
    knowledge_points: list[str]
    selected_tools: list[str]
    sources: list[dict]


# --------------------------------------------------------------------------
# 仓储：conversations / messages 的读写只此一处
# --------------------------------------------------------------------------



def _heal_sources(
    sources: list[dict] | None,
    by_name: dict[str, str],
    valid_ids: set[str],
) -> tuple[list[dict] | None, int]:
    """把历史消息里失效的 `file_id` 按文件名重新对上。

    旧消息要么没有 `file_id`，要么指向后来被删/重传的文件。前端点角标会 404，
    用户只看到「原文加载失败」。这里在读取历史时按 `doc_title == 原文件名`
    在**同一个笔记本**里找回；找不回就保留原样，由前端说明。
    """
    if not sources:
        return sources, 0
    fixed = 0
    for source in sources:
        file_id = source.get("file_id")
        if file_id and str(file_id) in valid_ids:
            continue
        title = source.get("doc_title")
        replacement = by_name.get(str(title)) if title else None
        if replacement and replacement != file_id:
            source["file_id"] = replacement
            fixed += 1
    return sources, fixed


class ChatRepository:
    """会话与消息的数据访问。

    session_factory 可注入：单测用内存替身，真实链路用 storage.database.get_session。
    """

    def __init__(self, session_factory=get_session) -> None:
        self._session = session_factory

    async def create_conversation(self, notebook_id: str, title: str) -> str:
        conversation_id = uuid.uuid4()
        now = datetime.utcnow()
        async with self._session() as session:
            await session.execute(
                text(
                    "INSERT INTO conversations "
                    "(id, notebook_id, title, created_at, last_message_at) "
                    "VALUES (:id, :notebook_id, :title, :now, :now)"
                ),
                {
                    "id": conversation_id,
                    "notebook_id": uuid.UUID(str(notebook_id)),
                    "title": title,
                    "now": now,
                },
            )
        logger.info(
            "conversation_created",
            conversation_id=str(conversation_id),
            notebook_id=notebook_id,
        )
        return str(conversation_id)

    async def get_conversation(self, conversation_id: str) -> dict | None:
        """取会话元信息；不存在返回 None（由调用方决定 404 口径）。"""
        try:
            cid = uuid.UUID(str(conversation_id))
        except (TypeError, ValueError):
            return None

        async with self._session() as session:
            row = (
                await session.execute(
                    text(
                        "SELECT id, notebook_id, title, created_at, last_message_at "
                        "FROM conversations WHERE id = :id"
                    ),
                    {"id": cid},
                )
            ).mappings().first()

        if row is None:
            return None
        return {
            "conversation_id": str(row["id"]),
            "notebook_id": str(row["notebook_id"]),
            "title": row["title"],
            "created_at": row["created_at"],
            "last_message_at": row["last_message_at"],
        }

    async def load_messages(self, conversation_id: str) -> list[dict]:
        """按 created_at 升序取全部消息（截断在内存里做，见 select_recent）。

        一并带出 sources / stages / selected_tools：历史面板要展示「这条回答引用了
        哪些切片、经过哪些阶段、选了哪些工具」，而喂模型的那一侧只取 content，
        多带几个字段不影响 prompt。

        status / error_code（migration 008）：这条消息的终态与失败原因码。
        **这里一条都不滤**——历史面板要看到失败的半截回答，重新生成要靠
        「库里最后一条 user / assistant」定位；「哪条能喂回模型」是
        select_for_model 的职责，两件事别混在一起。
        """
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT role, content, sources, stages, selected_tools, "
                        "status, error_code, created_at FROM messages "
                        "WHERE conversation_id = :cid ORDER BY created_at, id"
                    ),
                    {"cid": uuid.UUID(str(conversation_id))},
                )
            ).mappings().all()

            # 历史消息里的 file_id 可能已失效：按文件名在笔记本内重新对齐
            by_name: dict[str, str] = {}
            valid_ids: set[str] = set()
            if any(row["sources"] for row in rows):
                notebook_id = await session.scalar(
                    text("SELECT notebook_id FROM conversations WHERE id = :cid"),
                    {"cid": uuid.UUID(str(conversation_id))},
                )
                if notebook_id is not None:
                    file_rows = (
                        await session.execute(
                            text(
                                "SELECT f.original_filename AS name, nf.file_id "
                                "FROM notebook_files nf JOIN files f ON f.id = nf.file_id "
                                "WHERE nf.notebook_id = :nid ORDER BY nf.added_at"
                            ),
                            {"nid": notebook_id},
                        )
                    ).mappings().all()
                    for file_row in file_rows:
                        file_id = str(file_row["file_id"])
                        valid_ids.add(file_id)
                        # 同名文件取最后上传的那份
                        by_name[str(file_row["name"])] = file_id

        healed = []
        for row in rows:
            sources, fixed = _heal_sources(row["sources"], by_name, valid_ids)
            if fixed:
                logger.info("sources_healed", conversation_id=str(conversation_id), fixed=fixed)
            healed.append({**row, "sources": sources})

        rows = healed

        return [
            {
                "role": row["role"],
                "content": row["content"],
                "sources": row["sources"],
                "stages": row["stages"],
                "selected_tools": row["selected_tools"],
                "status": row["status"],
                "error_code": row["error_code"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    async def list_conversations(self, notebook_id: str) -> list[dict]:
        """笔记本内的会话列表：置顶优先，其次最近消息倒序（左侧历史会话列表用）。

        已归档的会话**照样返回**：前端自己按 is_archived 分组，服务端不帮它过滤，
        排序口径也不因归档而变。
        """
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT c.id, c.title, c.created_at, c.last_message_at, "
                        "       c.is_pinned, c.archived_at, COUNT(m.id) AS message_count "
                        "FROM conversations c "
                        "LEFT JOIN messages m ON m.conversation_id = c.id "
                        "WHERE c.notebook_id = :nid "
                        "GROUP BY c.id "
                        "ORDER BY c.is_pinned DESC, "
                        "         c.last_message_at DESC NULLS LAST, "
                        "         c.created_at DESC"
                    ),
                    {"nid": uuid.UUID(str(notebook_id))},
                )
            ).mappings().all()

        return [
            {
                "conversation_id": str(row["id"]),
                "title": row["title"],
                "created_at": _iso(row["created_at"]),
                "last_message_at": _iso(row["last_message_at"]),
                "message_count": row["message_count"],
                "is_pinned": bool(row["is_pinned"]),
                "is_archived": bool(row["archived_at"]),
            }
            for row in rows
        ]

    async def update_conversation(
        self,
        conversation_id: str,
        *,
        title: str | None = None,
        is_pinned: bool | None = None,
        is_archived: bool | None = None,
    ) -> dict | None:
        """改标题 / 置顶 / 归档状态（只改传入的字段），返回更新后的会话摘要。

        title 与 is_pinned 走 COALESCE：「没传」= NULL = 保持原值，false 是有效值。
        archived_at 不能这么写——取消归档要把列写回 NULL，而 COALESCE 的 NULL
        语义正好是「保持原值」。所以用 CASE 区分三态：没传保持、true 写当前时间、
        false 写 NULL。CAST 不能省：asyncpg 无法推断 NULL 参数的类型。

        时间用 now() AT TIME ZONE 'UTC' 而不是裸 now()：now() 是 timestamptz，直接
        存进 timestamp 列会按服务器 TimeZone 换算（本机是 +08），与 created_at
        （Python utcnow）差一个时区。这里固定成 UTC 的 naive 时间，同表同一把尺子。
        """
        cid = uuid.UUID(str(conversation_id))
        async with self._session() as session:
            row = (
                await session.execute(
                    text(
                        "UPDATE conversations "
                        "SET title = COALESCE(CAST(:title AS varchar), title), "
                        "    is_pinned = COALESCE(CAST(:is_pinned AS boolean), is_pinned), "
                        "    archived_at = CASE CAST(:is_archived AS boolean) "
                        "        WHEN true THEN now() AT TIME ZONE 'UTC' "
                        "        WHEN false THEN NULL "
                        "        ELSE archived_at "
                        "    END "
                        "WHERE id = :cid "
                        "RETURNING id, title, created_at, last_message_at, is_pinned, "
                        "  archived_at, "
                        "  (SELECT COUNT(*) FROM messages m "
                        "   WHERE m.conversation_id = conversations.id) AS message_count"
                    ),
                    {
                        "title": title,
                        "is_pinned": is_pinned,
                        "is_archived": is_archived,
                        "cid": cid,
                    },
                )
            ).mappings().first()

        if row is None:
            return None
        return {
            "conversation_id": str(row["id"]),
            "title": row["title"],
            "created_at": _iso(row["created_at"]),
            "last_message_at": _iso(row["last_message_at"]),
            "message_count": row["message_count"],
            "is_pinned": bool(row["is_pinned"]),
            "is_archived": bool(row["archived_at"]),
        }

    async def delete_conversation(self, conversation_id: str) -> None:
        """删会话并连带删掉它的消息。

        显式删 messages 而不依赖 FK 的 ON DELETE CASCADE：建表路径（create_all）
        与历史库的约束状态不一定一致，显式删在两个 session 之上都成立，而且
        「先删子行再删父行」在同一个事务里，语义一眼可见。
        """
        cid = uuid.UUID(str(conversation_id))
        async with self._session() as session:
            await session.execute(
                text("DELETE FROM messages WHERE conversation_id = :cid"), {"cid": cid}
            )
            await session.execute(
                text("DELETE FROM conversations WHERE id = :cid"), {"cid": cid}
            )
        logger.info("conversation_deleted", conversation_id=str(conversation_id))

    async def write_turn(
        self,
        *,
        conversation_id: str,
        notebook_id: str,
        is_new: bool,
        title: str,
        answer: str,
        user_message: str | None = None,
        sources: list[dict] | None = None,
        stages: list[str] | None = None,
        selected_tools: list[str] | None = None,
        replace_last_assistant: bool = False,
        status: str = MESSAGE_STATUS_OK,
        error_code: str | None = None,
    ) -> None:
        """把整轮问答一次写进库（新会话时连同 conversations 行）。

        唯一的写消息路径。一个 session 就是一个事务（get_session 退出时 commit）：
        会话、提问、回答要么全在，要么全不在。调用时机由执行器保证：成功轮在图上
        跑完之后调一次，失败轮在异常被捕获之后调一次（重新生成失败不调，只写运行
        记录），取消时由执行器另起任务调一次（status=interrupted）。三条路径互斥
        由执行器的终态认领保证，不靠本方法判断。

        三个模式参数：
        - user_message=None：本轮不新增提问（重新生成时提问已经在库里，不能再写一条）
        - replace_last_assistant=True：先删掉库里末尾那条 assistant，再写新的。
          删除与写入在同一个事务里；取消时执行器的 interrupt 回调会跳过本方法，
          旧回答原样保留。
        - status / error_code：回答行的终态（ADR-002 切片三 B1）。默认 ok / None，
          失败轮由服务层传 failed + 错误码，正文是 ≤200 字失败说明。形状与成功轮
          完全一致——失败也走这一个方法、这一个事务，不许另写一条 SQL 路径。

        提问行永远是 ok：失败的是回答，不是提问。它不显式写 status，靠列默认值
        落成 'ok'（migration 008 的 DEFAULT）。
        """
        cid = uuid.UUID(str(conversation_id))
        now = datetime.utcnow()
        # 提问与回答必须能排出先后。created_at 的精度只到微秒，同一事务里连续两次
        # utcnow() 极易拿到同一个值；而 load_messages 按 (created_at, id) 排序，
        # id 又是随机 UUID —— 时间戳相同时顺序就是随机的，历史里会出现「回答排在
        # 提问前面」。把助手消息显式设为晚 1 微秒，顺序才钉死。
        assistant_at = now + timedelta(microseconds=1)

        async with self._session() as session:
            if is_new:
                await session.execute(
                    text(
                        "INSERT INTO conversations "
                        "(id, notebook_id, title, created_at, last_message_at) "
                        "VALUES (:id, :notebook_id, :title, :now, :now)"
                    ),
                    {
                        "id": cid,
                        "notebook_id": uuid.UUID(str(notebook_id)),
                        "title": title,
                        "now": now,
                    },
                )

            # 用户消息：sources / stages / selected_tools 对本行无意义，明确写 NULL
            if user_message is not None:
                await session.execute(
                    text(
                        "INSERT INTO messages "
                        "(id, conversation_id, role, content, sources, stages, "
                        "selected_tools, created_at) "
                        "VALUES (:id, :cid, 'user', :content, NULL, NULL, NULL, :now)"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "cid": cid,
                        "content": user_message,
                        "now": now,
                    },
                )
            if replace_last_assistant:
                await session.execute(
                    text(
                        "DELETE FROM messages WHERE id = ("
                        "SELECT id FROM messages WHERE conversation_id = :cid "
                        "AND role = 'assistant' "
                        "ORDER BY created_at DESC, id DESC LIMIT 1)"
                    ),
                    {"cid": cid},
                )
            await session.execute(
                text(
                    "INSERT INTO messages "
                    "(id, conversation_id, role, content, sources, stages, "
                    "selected_tools, status, error_code, created_at) "
                    "VALUES (:id, :cid, 'assistant', :content, "
                    "CAST(:sources AS jsonb), CAST(:stages AS jsonb), "
                    "CAST(:selected_tools AS jsonb), :status, :error_code, :now)"
                ),
                {
                    "id": uuid.uuid4(),
                    "cid": cid,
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
            await session.execute(
                text("UPDATE conversations SET last_message_at = :now WHERE id = :cid"),
                {"now": assistant_at, "cid": cid},
            )

        logger.info(
            "chat_turn_written",
            conversation_id=str(conversation_id),
            is_new=is_new,
        )

    async def write_run(
        self,
        *,
        conversation_id: str,
        status: str,
        attempt_no: int = 1,
        step_count: int = 1,
        message_id: str | None = None,
        error_code: str | None = None,
        first_token_ms: int | None = None,
        total_ms: int | None = None,
        frame_count: int | None = None,
    ) -> None:
        """写一条生成终态记录（generation_runs，ADR-002 §二.6）。

        **只写终态**（completed / failed / interrupted），从不预写 running：没有
        running 行就没有「重启后永远活着的假行」，因此不需要心跳、不需要扫描器、
        不需要启动恢复。调用时机由执行器保证：成功 completed、失败 failed、取消
        interrupted（error_code=cancelled）。

        这次写入与回答**分开成两个事务**：run 是可查询的度量（失败率、首字
        P50/P90、attempt 分布），不是用户看到的内容。写 run 失败不该让一轮已经
        定性的对话变成另一个错误——吞掉还是上抛由调用方决定，执行器选择记日志。

        message_id 可空：重新生成失败只写 run、没有对应消息行；成功轮的消息 id 由
        write_turn 内部生成且不回传，这一片先写 NULL（已记为不一致项）。
        """
        async with self._session() as session:
            await session.execute(
                text(
                    "INSERT INTO generation_runs "
                    "(id, conversation_id, message_id, status, error_code, "
                    "attempt_no, step_count, first_token_ms, total_ms, frame_count, "
                    "created_at) "
                    "VALUES (:id, :cid, :mid, :status, :error_code, :attempt_no, "
                    ":step_count, :first_token_ms, :total_ms, :frame_count, :now)"
                ),
                {
                    "id": uuid.uuid4(),
                    "cid": uuid.UUID(str(conversation_id)),
                    "mid": uuid.UUID(str(message_id)) if message_id else None,
                    "status": status,
                    "error_code": error_code,
                    "attempt_no": attempt_no,
                    "step_count": step_count,
                    "first_token_ms": first_token_ms,
                    "total_ms": total_ms,
                    "frame_count": frame_count,
                    # 显式给 UTC：server_default now() 是服务器时区换算值，混用会差 8 小时
                    "now": datetime.utcnow(),
                },
            )
        logger.info(
            "generation_run_written",
            conversation_id=str(conversation_id),
            status=status,
        )


def _json(value) -> str:
    """JSONB 列用 CAST(:param AS jsonb) 写入，需要先序列化成字符串。"""
    return json.dumps(value, ensure_ascii=False)


default_repository = ChatRepository()


# --------------------------------------------------------------------------
# 上下文窗口：token 预算 + 最少保留条数
# --------------------------------------------------------------------------


def estimate_tokens(text: str) -> int:
    """粗估 token 数；只用来做"取最近一段"的预算判断，不追求精确。

    中日韩字符按 1 token/字（与主流分词器对中文的实际切分接近），其余字符按
    4 字符/token。比按 len(text)/4 统一估更贴合本项目的真实语料（中文课件）。
    """
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    others = len(text) - cjk
    return cjk + max(0, others) // 4 + MESSAGE_TOKEN_OVERHEAD


def select_recent(
    history: list[dict],
    *,
    max_tokens: int | None = None,
    min_messages: int | None = None,
) -> list[dict]:
    """从最新往回取，直到超出预算；**至少保留最近 min_messages 条**。

    为什么要有下限：单条消息就可能超预算（用户贴一篇长文），如果严格按预算
    截，会把整个历史切成 0 条，模型当场失忆。下限保证最后 2 轮永远在。
    """
    if not history:
        return []

    settings = get_settings()
    budget = settings.chat_history_max_tokens if max_tokens is None else max_tokens
    floor = settings.chat_history_min_messages if min_messages is None else min_messages
    floor = min(floor, len(history))

    selected: list[dict] = []
    used = 0
    for row in reversed(history):
        cost = estimate_tokens(row.get("content") or "")
        if len(selected) >= floor and used + cost > budget:
            break
        selected.append(row)
        used += cost

    selected.reverse()
    return selected


def select_for_model(history: Iterable[dict]) -> list[dict]:
    """筛出能喂回模型的历史行：只留终态为 'ok' 的消息（ADR-002 §二.3）。

    为什么必须筛：失败 / 中断的行里是「生成失败」的半截正文或错误文案。把它当
    自己上一版回答喂回去，模型会顺着这半截话继续写（甚至把错误文案当结论）。

    缺 status 的行按 'ok' 处理：read 路径之外的调用方（内存仓储、旧测试替身）
    没有这一列；不这么兜，它们会在过滤这一步整片消失。真实库里该列 NOT NULL
    DEFAULT 'ok'，不存在缺值。

    过滤放在截断**之前**：非 ok 的行不该占用 token 预算，否则一条失败的长回答
    能把真正有用的历史挤出窗口。
    """
    return [
        row
        for row in history
        if (row.get("status") or MESSAGE_STATUS_OK) == MESSAGE_STATUS_OK
    ]


def _title_from(message: str) -> str:
    """用首条用户消息的前 20 个字做会话标题（不额外调 LLM）。"""
    title = " ".join((message or "").split())[:TITLE_MAX_CHARS]
    return title or FALLBACK_TITLE


def _iso(value: datetime | None) -> str | None:
    """把库里的时间序列化成带时区的 ISO 8601。

    库里存的是 naive UTC（`datetime.utcnow()`）。直接 `.isoformat()` 会得到
    `2026-11-17T14:33:00`——没有时区信息，前端 `new Date()` 会按**本地**解析，
    于是会话列表与历史消息统一差 8 小时。补上 UTC 标记后前端才能正确换算。
    """
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


# --------------------------------------------------------------------------
# 用例
# --------------------------------------------------------------------------


async def list_conversations(
    notebook_id: str,
    user_id: str,
    *,
    repository: ChatRepository | None = None,
    notebooks: NotebookService | None = None,
) -> list[dict]:
    """笔记本内的历史会话列表（左侧栏用）。先判归属，再查。"""
    repo = repository or default_repository
    notebooks = notebooks or notebook_service
    notebook = await notebooks.require_notebook(notebook_id, user_id)
    return await repo.list_conversations(notebook["notebook_id"])


async def load_conversation_messages(
    notebook_id: str,
    conversation_id: str,
    user_id: str,
    *,
    repository: ChatRepository | None = None,
    notebooks: NotebookService | None = None,
) -> list[dict]:
    """取某个历史会话的全部消息（切换会话后回填界面用）。

    同样先判笔记本归属；会话不属于该笔记本时按 404 处理，不区分 403。
    """
    repo = repository or default_repository
    notebooks = notebooks or notebook_service
    notebook = await notebooks.require_notebook(notebook_id, user_id)

    conversation = await repo.get_conversation(conversation_id)
    if conversation is None or conversation["notebook_id"] != notebook["notebook_id"]:
        raise NotFoundException("会话不存在")

    rows = await repo.load_messages(conversation["conversation_id"])
    return [
        {
            "role": row["role"],
            "content": row["content"],
            "created_at": _iso(row.get("created_at")),
            "sources": row.get("sources"),
            "stages": row.get("stages"),
            "selected_tools": row.get("selected_tools"),
            # 终态：前端要区分「完整回答 / 失败 / 被中断」。缺值按 ok 兜底，
            # 与 select_for_model 的兜底同一口径（内存替身没有这一列）。
            "status": row.get("status") or MESSAGE_STATUS_OK,
            "error_code": row.get("error_code"),
        }
        for row in rows
    ]


# 会话标题长度：与笔记本标题同口径（strip 后 1..100 字）。超长直接 422 而不是
# 静默截断——截断会让用户以为改成功了，却在列表里看到被砍掉一截的标题。
CONVERSATION_TITLE_MAX_CHARS = 100


def _normalize_conversation_title(title: str) -> str:
    normalized = (title or "").strip()
    if not normalized:
        raise ValidationError("会话标题不能为空")
    if len(normalized) > CONVERSATION_TITLE_MAX_CHARS:
        raise ValidationError(
            f"会话标题过长（最多 {CONVERSATION_TITLE_MAX_CHARS} 字）"
        )
    return normalized


async def update_conversation(
    notebook_id: str,
    conversation_id: str,
    user_id: str,
    *,
    title: str | None = None,
    is_pinned: bool | None = None,
    is_archived: bool | None = None,
    repository: ChatRepository | None = None,
    notebooks: NotebookService | None = None,
) -> dict:
    """重命名 / 置顶 / 归档会话（只改传入的字段），返回更新后的会话摘要。

    归属口径与读历史一致：**先判笔记本归属，再碰会话**；不属于该笔记本的会话
    一律 404，不区分 403——否则 conversation_id 就成了一条跨笔记本探测信道。

    三个字段互相独立：只改归档状态不会动标题和置顶，反之亦然。
    """
    repo = repository or default_repository
    notebooks = notebooks or notebook_service
    notebook = await notebooks.require_notebook(notebook_id, user_id)

    conversation = await repo.get_conversation(conversation_id)
    if conversation is None or conversation["notebook_id"] != notebook["notebook_id"]:
        raise NotFoundException("会话不存在")

    normalized_title = (
        _normalize_conversation_title(title) if title is not None else None
    )
    updated = await repo.update_conversation(
        conversation["conversation_id"],
        title=normalized_title,
        is_pinned=is_pinned,
        is_archived=is_archived,
    )
    # 权限判定之后行被并发删掉：结果与「本来就没有」一致
    if updated is None:
        raise NotFoundException("会话不存在")
    logger.info(
        "conversation_updated",
        conversation_id=conversation["conversation_id"],
        title_changed=normalized_title is not None,
        is_pinned=is_pinned,
        is_archived=is_archived,
    )
    return updated


async def delete_conversation(
    notebook_id: str,
    conversation_id: str,
    user_id: str,
    *,
    repository: ChatRepository | None = None,
    notebooks: NotebookService | None = None,
) -> None:
    """删除会话，连带它的全部消息。

    第二次删除按 404 处理（不是幂等 204）：服务端不猜调用方意图，删一个已经不在
    的会话更可能是客户端状态过期，应该让它知道。
    """
    repo = repository or default_repository
    notebooks = notebooks or notebook_service
    notebook = await notebooks.require_notebook(notebook_id, user_id)

    conversation = await repo.get_conversation(conversation_id)
    if conversation is None or conversation["notebook_id"] != notebook["notebook_id"]:
        raise NotFoundException("会话不存在")

    await repo.delete_conversation(conversation["conversation_id"])


# --------------------------------------------------------------------------
# 用例
# --------------------------------------------------------------------------


async def prepare(
    turn: ChatTurn,
    *,
    repository: ChatRepository | None = None,
    notebooks: NotebookService | None = None,
) -> PreparedTurn:
    """校验归属、定位会话、加载历史。

    顺序有讲究：**先判笔记本归属再碰会话**。会话 ID 是客户端传的，如果先按
    conversation_id 查再校验，就会出现"用别人的会话 ID 试探出它存在与否"的信道；
    先确认这个笔记本属于当前用户，之后任何不属于该笔记本的会话一律按 404 处理。
    """
    repo = repository or default_repository
    notebooks = notebooks or notebook_service

    # 重新生成必须指定会话：没有会话就不知道该重跑哪一问。这是请求参数错误，
    # 在开流之前就该 422，不能拖到流里补一个 error 帧。
    if turn.regenerate and not turn.conversation_id:
        raise ValidationError("重新生成需要指定 conversation_id")

    notebook = await notebooks.require_notebook(turn.notebook_id, turn.user_id)
    notebook_id = notebook["notebook_id"]

    if turn.conversation_id:
        conversation = await repo.get_conversation(turn.conversation_id)
        # 不属于本笔记本 = 不存在（不区分 403/404，避免跨笔记本探测）
        if conversation is None or conversation["notebook_id"] != notebook_id:
            raise NotFoundException("会话不存在")
        conversation_id = conversation["conversation_id"]
        is_new = False
        if turn.regenerate:
            history, replace_last_assistant, question = await _regenerate_context(
                repo, conversation_id
            )
            # 本轮提问改为库里的那一句：请求体里的 message 被忽略，历史里才不会
            # 多出一条重复提问
            turn = replace(turn, message=question)
        else:
            history = await repo.load_messages(conversation_id)
            replace_last_assistant = False
    else:
        # 只生成 id，**不落库**：幂等写由 write_turn 在整轮结束（成功 / 失败 /
        # 已中断）时补上 conversations 行；不会出现空会话或半轮问答。
        conversation_id = str(uuid.uuid4())
        is_new = True
        replace_last_assistant = False
        # 新 id 库里必然没有消息，不去查（查了也是一次空扫）
        history = []

    selected = select_recent(select_for_model(history))

    prepared_turn = replace(
        turn,
        notebook_id=notebook_id,
        conversation_id=conversation_id,
    )
    logger.info(
        "chat_turn_prepared",
        conversation_id=conversation_id,
        notebook_id=notebook_id,
        is_new=is_new,
        regenerate=turn.regenerate,
        history_total=len(history),
        history_used=len(selected),
    )
    return PreparedTurn(
        turn=prepared_turn,
        notebook_id=notebook_id,
        conversation_id=conversation_id,
        history=selected,
        is_new=is_new,
        replace_last_assistant=replace_last_assistant,
    )


async def _regenerate_context(
    repo: ChatRepository, conversation_id: str
) -> tuple[list[dict], bool, str]:
    """重新生成要用的三样东西：历史、是否替换末尾回答、本轮提问。

    提问取**库里最后一条 user 消息**（请求体里的 message 被忽略），历史取它之前的
    部分，两个「不能」都在这儿保证：

    - 这条提问不能再进 history：state 会把它当本轮提问再追加一次，否则 prompt 里
      会出现两条一模一样的提问；
    - 末尾那条 assistant 不能进 history：模型会看着自己上一版回答再写一遍。

    返回的 bool 表示末尾是否真的有一条 assistant 要替换。历史遗留的「有提问没回答」
    会话里它是 False —— 这时只补写一条回答，绝不能去删上一轮的回答。
    """
    rows = await repo.load_messages(conversation_id)
    last_user = next(
        (index for index in range(len(rows) - 1, -1, -1) if rows[index]["role"] == "user"),
        None,
    )
    if last_user is None:
        raise ValidationError("这个会话还没有可重新生成的提问")
    trailing = rows[last_user + 1 :]
    return (
        # 与普通轮次同一口径：失败 / 中断的行不能进 prompt，否则模型会顺着
        # 上一轮的失败文案继续写。重新生成的「替换」语义不受影响——替换的是
        # 末尾那条 assistant（哪怕是 failed），由 write_turn 负责。
        select_for_model(rows[:last_user]),
        bool(trailing) and trailing[-1]["role"] == "assistant",
        rows[last_user]["content"],
    )


def _history_messages(history: Iterable[dict]) -> list:
    """DB 行 → LangChain 消息（role 只有 user / assistant 两种）。"""
    messages = []
    for row in history:
        content = row.get("content") or ""
        if row.get("role") == "assistant":
            messages.append(AIMessage(content=content))
        else:
            messages.append(HumanMessage(content=content))
    return messages


def _initial_state(prepared: PreparedTurn) -> AgentState:
    turn = prepared.turn
    return {
        "user_id": turn.user_id,
        "notebook_id": prepared.notebook_id,
        "conversation_id": prepared.conversation_id,
        "learning_path": turn.learning_path,
        # 历史 + 本轮提问；图末尾会把本轮回答也追加成 AIMessage（仅本轮可见）
        "messages": [*_history_messages(prepared.history), HumanMessage(content=turn.message)],
        "retrieved_context": [],
        "knowledge_points": [],
        "understanding_gaps": [],
        "exam_points": [],
        "selected_tools": [],
        "tool_results": [],
        "user_preference": {},
        "final_response": "",
        "retry_count": 0,
        # 生成循环（生成 ↔ 工具）：初始无待执行调用、无工具往返、未用额度
        "pending_tool_calls": [],
        "tool_messages": [],
        "search_count": 0,
        "exam_files": [],
        "tool_rounds": 0,
        "force_final": False,
        "draft_text": "",
        "invalid_citations": [],
    }


async def stream_events(
    prepared: PreparedTurn,
    *,
    graph=None,
    learner=None,
    repository: ChatRepository | None = None,
) -> AsyncIterator[dict]:
    """跑一轮对话，逐帧产出事件（stage / sources / token / done），并在收尾时入库。

    调用前必须先 await prepare(turn)：本函数假定 notebook_id / conversation_id
    已校验，历史已加载。

    这里只剩三件事：准备本轮状态（_initial_state）、把「这一轮是谁」翻成落库参数
    （write_args / fail_args）、把帧原样转发出去。跑图 → 累积产物 → 落库 → done
    的顺序在 agent/runner.py 的 TurnRunner 里，本函数不再重复那段循环。

    落库发生在 `async for` **之后**（TurnRunner 内部）：正常完成时一次事务写入。
    客户端断开时生成器被 close，执行器会在 finally 里甩一个独立任务写「已中断」
    （提问 + 半截回答或一句说明 + interrupted 运行记录）；重新生成且有旧回答时
    只写运行记录。

    失败轮也走 TurnRunner：它先按 fail_args 写「提问 + failed 回答」（重新生成时
    返回 None，只写运行记录），再写 failed run，最后把原样异常抛给接口层发 error
    帧。失败写库的唯一调用点在执行器，这里只提供参数。
    """
    graph = default_graph if graph is None else graph
    learner = default_learner if learner is None else learner
    repo = repository or default_repository

    turn = prepared.turn
    conversation_id = prepared.conversation_id

    # 触发偏好学习（异步，不阻塞主流程）；带上会话 id 让 LLM 请求归入同一会话。
    # 重新生成不学：同一句提问已经学过一遍，再跑一次会把「换个例子」这类规则
    # 又计数一遍，用户没表达任何新偏好却改了偏好。
    # 偏好学习暂停：现有的规则/抽取式 learner 与 Hermes 方案不同，继续写库会让
    # 评测结果被「历史学到的格式」干扰。偏好仍然照常读取、注入（默认全空），
    # 等 Hermes 接入后再恢复学习。learner 参数保留，调用方不用改。
    _ = learner

    # 落库参数：执行器只产出 answer / sources / stages / final_state，「这一轮是谁」
    # 由这里补上。整轮成功才落库：会话 + 提问 + 回答在一个事务里一次写完（重新
    # 生成时是「删末尾旧回答 + 写新回答」，不新增提问、不动会话标题）。
    def turn_fields() -> dict:
        """成功与失败共用的「这一轮是谁」：两条路径的参数形状必须一致。"""
        return {
            "conversation_id": conversation_id,
            "notebook_id": prepared.notebook_id,
            "is_new": prepared.is_new,
            "title": _title_from(turn.message),
            # 重新生成不新增提问：提问已经在库里，再写一条历史就重复了
            "user_message": None if turn.regenerate else turn.message,
            "replace_last_assistant": prepared.replace_last_assistant,
        }

    def message_fields(
        *,
        answer: str,
        sources: list[dict],
        stages: list[str],
        selected_tools: list[str],
    ) -> dict:
        """回答行的内容字段：成功与失败共用一份，加列只改这里。"""
        return {
            "answer": answer,
            "sources": sources,
            "stages": stages,
            "selected_tools": selected_tools,
        }

    def write_args(outcome: TurnOutcome) -> dict:
        return {
            **turn_fields(),
            **message_fields(
                answer=outcome.answer,
                sources=outcome.sources,
                stages=outcome.stages,
                selected_tools=outcome.final_state.get("selected_tools", []),
            ),
        }

    def interrupt_args(outcome: TurnOutcome) -> dict | None:
        """取消时写「已中断」：半截正文照写（用户已经看过），没有正文就写一句说明。

        重新生成且有旧回答可保留时返回 None（旧回答不动）；遗留「有提问没回答」
        的会话仍然写，否则用户点了取消后历史里什么都没有。
        """
        if turn.regenerate and prepared.replace_last_assistant:
            return None
        return {
            **turn_fields(),
            **message_fields(
                answer=outcome.answer.strip() or "生成已中断",
                sources=outcome.sources,
                stages=outcome.stages,
                selected_tools=outcome.final_state.get("selected_tools", []),
            ),
            "status": MESSAGE_STATUS_INTERRUPTED,
            "error_code": ERROR_CODE_CANCELLED,
        }

    def fail_args(exc: Exception, outcome: TurnOutcome) -> dict | None:
        """失败轮要写的消息参数；重新生成失败返回 None（旧回答原样保留）。

        正文换成失败说明而不是半截回答：半截正文既不能当答案看，也不能在下一轮
        被喂回模型。sources / stages 照写——「这一轮走到哪一步失败」是排查线索。
        """
        if turn.regenerate and prepared.replace_last_assistant:
            # 有旧回答可保留时才不动消息：删/盖它会让界面与库互相打脸
            # （前端失败也会 restore 回旧回答）。
            # 遗留的「有提问没回答」会话 replace_last_assistant=False：这时没有
            # 旧回答要保，失败行仍要写，否则历史里既看不到失败也没有重试入口。
            return None
        code = error_code_for(exc)
        return {
            **turn_fields(),
            **message_fields(
                answer=failure_message(exc),
                sources=outcome.sources,
                stages=outcome.stages,
                selected_tools=outcome.final_state.get("selected_tools", []),
            ),
            "status": MESSAGE_STATUS_FAILED,
            "error_code": code,
        }

    runner = TurnRunner(graph, repo)
    stream = runner.run(
        prepared,
        state_builder=_initial_state,
        persist=write_args,
        fail=fail_args,
        interrupt=interrupt_args,
    )
    try:
        # 帧原样转发：顺序、形状、done 都归执行器管，服务层不重排、不改写
        async for event in stream:
            yield event
    finally:
        # 取消 / 出错时把内层执行器一并关掉（它停在循环里的 yield 上，跳过落库）。
        # 这一句只清资源，不写库：persist 在生成器体内、async for 之后。
        await stream.aclose()


async def run(
    turn: ChatTurn,
    *,
    graph=None,
    learner=None,
    repository: ChatRepository | None = None,
    notebooks: NotebookService | None = None,
) -> ChatResult:
    """一次性 JSON 用例：自己完成校验与落库，然后把事件流收干。

    答案正文由 token 帧拼接而成，与 SSE 端点出的是同一份增量序列——两条端点
    的最终文本因此天然一致，不做二次生成。
    """
    prepared = await prepare(turn, repository=repository, notebooks=notebooks)

    text_parts: list[str] = []
    sources: list[dict] = []
    done: dict = {}

    async for event in stream_events(
        prepared, graph=graph, learner=learner, repository=repository
    ):
        kind = event.get("type")
        if kind == "token":
            text_parts.append(event.get("text", ""))
        elif kind == "sources":
            sources = event.get("sources", [])
        elif kind == "done":
            done = event

    return ChatResult(
        conversation_id=prepared.conversation_id,
        response="".join(text_parts),
        knowledge_points=done.get("knowledge_points", []),
        selected_tools=done.get("selected_tools", []),
        sources=sources,
    )
