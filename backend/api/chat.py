"""对话 HTTP 适配层。

这里只做三件事：参数校验、身份注入、把服务层的结果编码成 JSON 或 SSE。
会话归属、偏好学习、跑图都在 services/chat_service.py——两个端点共用同一条
执行路径，新增端点不会复制业务逻辑。
"""

import json
from typing import AsyncIterator, Literal

import structlog
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from agent import events
from auth.dependencies import get_current_user
from services.chat_service import (
    ChatTurn,
    default_graph as graph,  # 模块级持有，测试可整体替换成假 graph
    default_learner as learner,
    prepare,
    run,
    stream_events,
)

logger = structlog.get_logger()
router = APIRouter(prefix="/chat", tags=["chat"])


class ChatRequest(BaseModel):
    # 归属人不再从请求体读取：一律取 JWT 里的 username，避免越权访问他人会话
    session_id: str = ""
    message: str
    learning_path: Literal["A", "B", "C"] = "C"
    # 限定检索范围的文档 ID，None 表示全量
    document_ids: list[str] | None = None


class ChatSource(BaseModel):
    """回答引用的检索片段（字段映射见 agent/events.py 的 SOURCE_FIELDS）。"""

    doc_title: str
    chunk_index: int
    score: float
    content: str


class ChatResponse(BaseModel):
    session_id: str
    response: str
    knowledge_points: list[str] = []
    selected_tools: list[str] = []
    # 本轮答案引用的检索来源：未选文档时为全量检索结果，选中文档时只含选中文档
    sources: list[ChatSource] = []


def _turn(req: ChatRequest, current_user: str) -> ChatTurn:
    return ChatTurn(
        user_id=current_user,
        message=req.message,
        session_id=req.session_id,
        learning_path=req.learning_path,
        document_ids=req.document_ids,
    )


@router.post("/", response_model=ChatResponse)
async def chat(req: ChatRequest, current_user: str = Depends(get_current_user)):
    """
    多路径学习对话接口。

    - 路径 A：理解驱动（科普补强）
    - 路径 B：应试驱动（考点冲刺）
    - 路径 C：日常学习（讲解+练习）

    会话归属人取自 JWT（current_user）；复用已有 session_id 时先校验归属，
    防止拿着别人的 session_id 读取其对话上下文。
    """
    try:
        result = await run(_turn(req, current_user), graph=graph, learner=learner)
    except HTTPException:
        # 401 / 403 等业务异常自带 status 与 envelope，不能被折叠成 500
        raise
    except Exception as e:
        logger.error("chat_failed", error=str(e), session_id=req.session_id)
        raise HTTPException(status_code=500, detail=f"对话失败: {str(e)}")

    return ChatResponse(
        session_id=result.session_id,
        response=result.response,
        knowledge_points=result.knowledge_points,
        selected_tools=result.selected_tools,
        sources=result.sources,
    )


@router.post("/stream")
async def chat_stream(req: ChatRequest, current_user: str = Depends(get_current_user)):
    """同一请求体的流式版本：逐帧 `data: <json>` 推送回答过程。

    帧契约（每帧必有 type）见 agent/events.py；stage / sources / token / done
    四种帧覆盖"进度、引用来源、增量正文、收尾信息"。流已经打开之后的异常不会
    断开连接，而是补一个 error 帧——前端至少能拿到错误文案而不是一个空响应。
    """
    try:
        turn = await prepare(_turn(req, current_user))
    except HTTPException:
        # 归属校验失败属于请求本身有问题：在流打开前就用标准 envelope 返回
        raise
    except Exception as e:
        logger.error("chat_stream_failed", error=str(e), session_id=req.session_id)
        raise HTTPException(status_code=500, detail=f"对话失败: {str(e)}")

    return StreamingResponse(
        _sse_frames(turn),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            # 关掉 nginx 之类的响应缓冲，否则 token 会被攒到最后一起吐
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


def _frame(event: dict) -> str:
    """把一帧事件编码成 SSE 的 `data:` 行。

    ensure_ascii=False：中文 label 与正文直接可读，前端 JSON.parse 一样能解析；
    separators 去掉多余空格，省带宽也更贴近契约里的示例。
    """
    return f"data: {json.dumps(event, ensure_ascii=False, separators=(',', ':'))}\n\n"


async def _sse_frames(turn: ChatTurn) -> AsyncIterator[str]:
    try:
        async for event in stream_events(turn, graph=graph, learner=learner):
            yield _frame(event)
    except Exception as e:
        logger.error("chat_stream_failed", error=str(e), session_id=turn.session_id)
        yield _frame(events.error(f"对话失败: {str(e)}"))
