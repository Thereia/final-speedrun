"""对话 HTTP 适配层（笔记本内对话 + 历史消息）。

路径按 ADR-001 的契约挂在笔记本下，而「会话」这一层已经合并进笔记本：

    POST /api/notebooks/{notebook_id}/chat                       一次性 JSON
    POST /api/notebooks/{notebook_id}/chat/stream                SSE 逐帧
    GET  /api/notebooks/{notebook_id}/messages                   本笔记本的全部消息

笔记本自己的列表 / 详情 / 改名 / 置顶 / 归档 / 删除在 api/notebooks.py；
三个 /conversations 端点已随 conversations 表一起删除。

这里只做三件事：参数校验、身份注入、把服务层的结果编码成 JSON 或 SSE。
归属校验、历史加载、消息落库都在 services/chat_service.py——两个对话端点共用
同一条执行路径，新增端点不会复制业务逻辑。

请求体里没有 document_ids：检索范围默认是所在笔记本的全部文件；也没有 user_id：
身份一律取 JWT；也**没有 conversation_id**：本笔记本就是这段对话，双 id 传参
已随会话层一起删掉。

`file_ids` 是「只在这些资料里检索」的可选收窄（省略 = 全部）。它只收窄范围、
不放宽范围：每个 id 的归属与启用状态由 services/chat_service.py 在开流前校验，
不合法一律 404——检索范围就是数据边界，前端拦住一遍不算数。
"""

import json
from typing import AsyncIterator, Literal

import structlog
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from agent import events
from agent.failures import error_code_for, failure_message
from auth.dependencies import get_current_user
from exceptions import DeadlineExceeded, UpstreamError
from services.chat_service import (
    ChatTurn,
    default_graph as graph,  # 模块级持有，测试可整体替换
    default_preference_store as preferences,
    default_repository as repository,
    default_scheduler as scheduler,
    load_history,
    prepare,
    run,
    stream_events,
)
from services.notebook_service import notebook_service as notebooks

logger = structlog.get_logger()
router = APIRouter(prefix="/notebooks", tags=["chat"])


class ChatRequest(BaseModel):
    # 上限 4000 字：正常提问远低于此。不设限的话，超长输入会被原样送去上游，
    # 上游返回 400 后再以 error 帧透出给用户（实测 5 万字符会触发）。
    message: str = Field(min_length=1, max_length=4000)
    learning_path: Literal["A", "B", "C"] = "C"
    # 重新生成上一条回答：message 被忽略——本轮提问取库里最后一条 user 消息，
    # 旧回答被新回答原地替换。空笔记本（没有 user 消息）在开流前 422。
    regenerate: bool = False
    # 「只在这些资料里检索」：省略 / null / 空数组三者在出题那边同义（= 全部可用
    # 资料），这里照抄同一份契约，所以同一个前端勾选结果可以喂给两条链路。
    # 非空时每个 id 必须属于本笔记本、属于当前用户、且已启用，否则 404（见
    # services/chat_service.py 的 _resolve_file_scope）。
    file_ids: list[str] | None = None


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
    notebook_id: str
    response: str
    knowledge_points: list[str] = []
    selected_tools: list[str] = []
    # 本轮答案引用的检索片段（只含当前笔记本内命中的 chunk）
    sources: list[ChatSource] = []


class MessageItem(BaseModel):
    role: str
    content: str
    created_at: str | None = None
    sources: list[ChatSource] | None = None
    # 本轮经过的处理阶段（中文文案）。没有这一列时历史会话看不到「本轮流程」。
    stages: list[str] | None = None
    # 本轮选中的工具名。Pydantic 不加字段会静默丢掉——历史会话的工具列表因此一直丢。
    selected_tools: list[str] | None = None
    # 这条**提问**当时的检索范围（迁移 031）：null = 全部资料。前端「重新生成」
    # 只认它——刷新之后内存里没有别的痕迹可以还原范围。
    file_ids: list[str] | None = None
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
        regenerate=req.regenerate,
        file_ids=req.file_ids,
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

    归属人取自 JWT；查不到或不是当前用户的笔记本都返回 404（不区分 403，
    探测面更小）。
    """
    try:
        result = await run(
            _turn(notebook_id, req, current_user),
            graph=graph,
            repository=repository,
            notebooks=notebooks,
            preferences=preferences,
            scheduler=scheduler,
        )
    except (UpstreamError, DeadlineExceeded) as e:
        # 上游故障：状态码按异常类型走（503 / 504），正文仍是统一失败说明。
        # 不能让它落进下面的 `except HTTPException: raise`——那会把 policy 拼进去的
        # 上游报文（`str(exc)[:200]`，经常是整段 JSON）当 message 渲染给用户，
        # 而改前这条路是 failure_message 洗过的。
        logger.error("chat_failed", error=str(e), notebook_id=notebook_id)
        raise HTTPException(status_code=e.status_code, detail=failure_message(e)) from e
    except HTTPException:
        # 401 / 403 / 404 等业务异常自带 status 与 envelope，不能被折叠成 500
        raise
    except Exception as e:
        logger.error("chat_failed", error=str(e), notebook_id=notebook_id)
        # 用户看到的是统一失败说明，不是上游报文（原文只进日志与 error_code）
        raise HTTPException(status_code=500, detail=failure_message(e))

    return ChatResponse(
        notebook_id=result.notebook_id,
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
            preferences=preferences,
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


@router.get("/{notebook_id}/messages", response_model=MessageListResponse)
async def get_messages(
    notebook_id: str,
    current_user: str = Depends(get_current_user),
):
    """本笔记本的全部消息（打开笔记本 / 刷新页面后回填界面）：assistant 行带 sources。

    取代了原来的 /conversations/{cid}/messages：笔记本就是这段对话，没有第二层 id。
    归属判定与对话、文件、改删接口同一口径：不是自己的笔记本一律 404。
    """
    items = await load_history(
        notebook_id,
        current_user,
        repository=repository,
        notebooks=notebooks,
    )
    return MessageListResponse(messages=[MessageItem(**item) for item in items])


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
            prepared, graph=graph, repository=repository, scheduler=scheduler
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
            notebook_id=getattr(prepared, "notebook_id", ""),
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
