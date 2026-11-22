"""对话 HTTP 适配层（笔记本内对话 + 历史会话）。

路径按 ADR-001 的契约挂在笔记本下：

    POST /api/notebooks/{notebook_id}/chat                       一次性 JSON
    POST /api/notebooks/{notebook_id}/chat/stream                SSE 逐帧
    GET  /api/notebooks/{notebook_id}/conversations              历史会话列表
    GET  /api/notebooks/{notebook_id}/conversations/{id}/messages 某个会话的消息
    PATCH  .../conversations/{id}                                重命名 / 置顶 / 归档
    DELETE .../conversations/{id}                                删除会话及其消息

这里只做三件事：参数校验、身份注入、把服务层的结果编码成 JSON 或 SSE。
归属校验、会话定位、历史加载、消息落库都在 services/chat_service.py——两个对话
端点共用同一条执行路径，新增端点不会复制业务逻辑。

请求体里没有 document_ids：检索范围就是所在笔记本的全部文件；也没有 user_id：
身份一律取 JWT；会话标识叫 conversation_id（早期的 session_id 已废弃）。
"""

import json
from typing import AsyncIterator, Literal

import structlog
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, model_validator

from agent import events
from agent.failures import error_code_for, failure_message
from auth.dependencies import get_current_user
from services.chat_service import (
    ChatTurn,
    default_graph as graph,  # 模块级持有，测试可整体替换
    default_learner as learner,
    default_repository as repository,
    delete_conversation,
    list_conversations,
    load_conversation_messages,
    prepare,
    run,
    stream_events,
    update_conversation,
)
from services.notebook_service import notebook_service as notebooks

logger = structlog.get_logger()
router = APIRouter(prefix="/notebooks", tags=["chat"])


class ChatRequest(BaseModel):
    # 上限 4000 字：正常提问远低于此。不设限的话，超长输入会被原样送去上游，
    # 上游返回 400 后再以 error 帧透出给用户（实测 5 万字符会触发）。
    message: str = Field(min_length=1, max_length=4000)
    learning_path: Literal["A", "B", "C"] = "C"
    # 空/缺省 = 在本笔记本内新开会话；给定则续聊（不属于本笔记本时按 404 处理）
    conversation_id: str | None = None
    # 重新生成上一条回答：必须带 conversation_id（缺失在开流前 422），message 被
    # 忽略——本轮提问取库里最后一条 user 消息，旧回答被新回答原地替换。
    regenerate: bool = False


class ChatSource(BaseModel):
    """回答引用的检索片段（字段映射见 agent/events.py 的 SOURCE_FIELDS）。

    后两个字段必须带默认值：历史消息存的是旧 JSON，里面没有它们，缺省值能让
    回看旧会话照常 200（不给默认值就是 422）。
    """

    doc_title: str
    chunk_index: int
    score: float
    content: str
    # 原文定位：拿 file_id 请求 GET /notebooks/{nid}/files/{fid}/raw
    file_id: str | None = None
    # DOCX 没有页概念，这里就是 None（不是 0/1）
    page_number: int | None = None


class ChatResponse(BaseModel):
    conversation_id: str
    response: str
    knowledge_points: list[str] = []
    selected_tools: list[str] = []
    # 本轮答案引用的检索片段（只含当前笔记本内命中的 chunk）
    sources: list[ChatSource] = []


class ConversationItem(BaseModel):
    conversation_id: str
    title: str | None = None
    created_at: str | None = None
    last_message_at: str | None = None
    message_count: int = 0
    # 置顶会话在列表里排最前；前端据此渲染图钉状态
    is_pinned: bool = False
    # 已归档会话仍在列表里（前端自己分组），排序口径不受归档影响
    is_archived: bool = False


class ConversationUpdate(BaseModel):
    """PATCH 请求体：三个字段至少给一个，否则 422（空 PATCH 是客户端 bug）。"""

    title: str | None = None
    is_pinned: bool | None = None
    is_archived: bool | None = None

    @model_validator(mode="after")
    def _require_at_least_one_field(self):
        if (
            self.title is None
            and self.is_pinned is None
            and self.is_archived is None
        ):
            raise ValueError("至少提供 title、is_pinned 或 is_archived 之一")
        return self


class ConversationListResponse(BaseModel):
    conversations: list[ConversationItem]


class MessageItem(BaseModel):
    role: str
    content: str
    created_at: str | None = None
    sources: list[ChatSource] | None = None
    # 本轮经过的处理阶段（中文文案）。没有这一列时历史会话看不到「本轮流程」。
    stages: list[str] | None = None
    # 本轮选中的工具名。Pydantic 不加字段会静默丢掉——历史会话的工具列表因此一直丢。
    selected_tools: list[str] | None = None
    # 这条消息的终态（ADR-002 §二.3）：ok / failed / interrupted。旧前端忽略新字段
    # 即可照常渲染；带默认值是为了历史 JSON 里没有它时仍 200 而不是 422。
    status: str = "ok"
    # 失败原因码（upstream_error / upstream_timeout / internal），只有非 ok 才有
    error_code: str | None = None


class MessageListResponse(BaseModel):
    messages: list[MessageItem]


def _turn(notebook_id: str, req: ChatRequest, current_user: str) -> ChatTurn:
    return ChatTurn(
        user_id=current_user,
        notebook_id=notebook_id,
        message=req.message,
        learning_path=req.learning_path,
        conversation_id=req.conversation_id or "",
        regenerate=req.regenerate,
    )


@router.post("/{notebook_id}/chat", response_model=ChatResponse)
async def chat(
    notebook_id: str,
    req: ChatRequest,
    current_user: str = Depends(get_current_user),
):
    """
    多路径学习对话接口（一次性返回）。

    - 路径 A：理解驱动（科普补强）
    - 路径 B：应试驱动（考点冲刺）
    - 路径 C：日常学习（讲解+练习）

    归属人取自 JWT；笔记本不属于当前用户返回 403，不存在返回 404。会话只能在
    自己的笔记本内续聊，跨笔记本的 conversation_id 一律 404。
    """
    try:
        result = await run(
            _turn(notebook_id, req, current_user),
            graph=graph,
            learner=learner,
            repository=repository,
            notebooks=notebooks,
        )
    except HTTPException:
        # 401 / 403 / 404 等业务异常自带 status 与 envelope，不能被折叠成 500
        raise
    except Exception as e:
        logger.error("chat_failed", error=str(e), notebook_id=notebook_id)
        # 用户看到的是统一失败说明，不是上游报文（原文只进日志与 error_code）
        raise HTTPException(status_code=500, detail=failure_message(e))

    return ChatResponse(
        conversation_id=result.conversation_id,
        response=result.response,
        knowledge_points=result.knowledge_points,
        selected_tools=result.selected_tools,
        sources=result.sources,
    )


@router.post("/{notebook_id}/chat/stream")
async def chat_stream(
    notebook_id: str,
    req: ChatRequest,
    current_user: str = Depends(get_current_user),
):
    """同一请求体的流式版本：逐帧 `data: <json>` 推送回答过程。

    帧契约（每帧必有 type）见 agent/events.py；stage / sources / token / done
    四种帧覆盖"进度、引用来源、增量正文、收尾信息"。流已经打开之后的异常不会
    断开连接，而是补一个 error 帧——前端至少能拿到错误文案而不是一个空响应。
    """
    try:
        prepared = await prepare(
            _turn(notebook_id, req, current_user),
            repository=repository,
            notebooks=notebooks,
        )
    except HTTPException:
        # 归属校验失败属于请求本身有问题：在流打开前就用标准 envelope 返回
        raise
    except Exception as e:
        logger.error("chat_stream_failed", error=str(e), notebook_id=notebook_id)
        raise HTTPException(status_code=500, detail=failure_message(e))

    return StreamingResponse(
        _sse_frames(prepared),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            # 关掉 nginx 之类的响应缓冲，否则 token 会被攒到最后一起吐
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.get("/{notebook_id}/conversations", response_model=ConversationListResponse)
async def get_conversations(
    notebook_id: str,
    current_user: str = Depends(get_current_user),
):
    """笔记本内的历史会话（左侧栏）：按最近消息倒序，含消息条数。

    已归档的会话也返回（is_archived=True），前端自己分成「已归档」分组；
    排序口径是 is_pinned DESC, last_message_at DESC NULLS LAST, created_at DESC。
    """
    items = await list_conversations(
        notebook_id,
        current_user,
        repository=repository,
        notebooks=notebooks,
    )
    return ConversationListResponse(
        conversations=[ConversationItem(**item) for item in items]
    )


@router.get(
    "/{notebook_id}/conversations/{conversation_id}/messages",
    response_model=MessageListResponse,
)
async def get_conversation_messages(
    notebook_id: str,
    conversation_id: str,
    current_user: str = Depends(get_current_user),
):
    """某个历史会话的全部消息（切换会话后回填界面）：assistant 行带 sources。"""
    items = await load_conversation_messages(
        notebook_id,
        conversation_id,
        current_user,
        repository=repository,
        notebooks=notebooks,
    )
    return MessageListResponse(messages=[MessageItem(**item) for item in items])


@router.patch(
    "/{notebook_id}/conversations/{conversation_id}",
    response_model=ConversationItem,
)
async def patch_conversation(
    notebook_id: str,
    conversation_id: str,
    req: ConversationUpdate,
    current_user: str = Depends(get_current_user),
):
    """重命名 / 置顶 / 归档会话；三个字段至少给一个。

    归属口径与读历史一致：别的笔记本的会话 id 一律 404，不给跨笔记本探测留信道。
    标题为空或超过 100 字按 422 拒绝（不静默截断）。归档只改 archived_at，
    不删消息、也不把会话从列表里摘掉。
    """
    data = await update_conversation(
        notebook_id,
        conversation_id,
        current_user,
        title=req.title,
        is_pinned=req.is_pinned,
        is_archived=req.is_archived,
        repository=repository,
        notebooks=notebooks,
    )
    return ConversationItem(**data)


@router.delete("/{notebook_id}/conversations/{conversation_id}", status_code=204)
async def remove_conversation(
    notebook_id: str,
    conversation_id: str,
    current_user: str = Depends(get_current_user),
):
    """删除会话，连带它的全部消息。第二次删除（或别人的会话）返回 404。"""
    await delete_conversation(
        notebook_id,
        conversation_id,
        current_user,
        repository=repository,
        notebooks=notebooks,
    )


def _frame(event: dict) -> str:
    """把一帧事件编码成 SSE 的 `data:` 行。

    ensure_ascii=False：中文 label 与正文直接可读，前端 JSON.parse 一样能解析；
    separators 去掉多余空格，省带宽也更贴近契约里的示例。
    """
    return f"data: {json.dumps(event, ensure_ascii=False, separators=(',', ':'))}\n\n"


def _with_seq(event: dict, seq: int) -> dict:
    """给一帧补上序号（ADR-002 §二.5，注入点只在传输层）。

    节点构造的帧保持纯函数、不带 seq；序号是「这一路 SSE 输出」的属性，所以在
    编码前统一加。复制而不是原地改：同一帧对象可能已被观测点（on_event）拿去过。

    done 额外带 last_seq（等于它自己的 seq）：光看 seq 有没有跳号，查不出「最后一
    帧在传输途中丢了」——前面的序号照样稠密；带上总数，前端才能判定收全了没有。
    """
    sequenced = {**event, "seq": seq}
    if event.get("type") == "done":
        sequenced["last_seq"] = seq
    return sequenced


async def _sse_frames(prepared) -> AsyncIterator[str]:
    seq = 0
    try:
        async for event in stream_events(
            prepared, graph=graph, learner=learner, repository=repository
        ):
            # 先编码成功再提交序号：编码抛错时号不消耗，后续帧仍稠密
            next_seq = seq + 1
            text = _frame(_with_seq(event, next_seq))
            seq = next_seq
            yield text
    except Exception as e:
        logger.error(
            "chat_stream_failed",
            error=str(e),
            conversation_id=getattr(prepared, "conversation_id", ""),
        )
        # 分类与「失败行写什么 error_code」是同一个函数（agent/failures.py）：
        # 前端看到的 code 与库里的 error_code 因此不会各说各话。
        # 注意：本切片前端还没消费 code（只显示 message），接入是下一片。
        code = error_code_for(e)
        # error 帧同样是这一路输出的一帧，接着已发出的序号往下编：撞号会被前端
        # 当成重复帧丢掉，错误文案就看不见了。它不带 last_seq（这一轮没有收全）。
        next_seq = seq + 1
        text = _frame(
            _with_seq(events.error(failure_message(e), code=code), next_seq)
        )
        seq = next_seq
        yield text
