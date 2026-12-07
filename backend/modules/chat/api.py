
import json
from typing import AsyncIterator, Literal

import structlog
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from modules.chat.agent import events
from modules.chat.agent.failures import error_code_for, failure_message
from modules.auth.gate import get_current_user
from exceptions import DeadlineExceeded, UpstreamError
from modules.chat.service import ChatTurn, default_graph as graph, default_preference_store as preferences, default_repository as repository, default_scheduler as scheduler, load_history, prepare, run, stream_events
from modules.notebook.service import notebook_service as notebooks

logger = structlog.get_logger()
router = APIRouter(prefix="/notebooks", tags=["chat"])


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    learning_path: Literal["A", "B", "C"] = "C"
    regenerate: bool = False
    file_ids: list[str] | None = None


class ChatSource(BaseModel):

    doc_title: str
    chunk_index: int
    score: float
    content: str
    file_id: str | None = None
    page_number: int | None = None


class ChatResponse(BaseModel):
    notebook_id: str
    response: str
    knowledge_points: list[str] = []
    selected_tools: list[str] = []
    sources: list[ChatSource] = []


class MessageItem(BaseModel):
    role: str
    content: str
    created_at: str | None = None
    sources: list[ChatSource] | None = None
    stages: list[str] | None = None
    selected_tools: list[str] | None = None
    file_ids: list[str] | None = None
    status: str = "ok"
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
        logger.error("chat_failed", error=str(e), notebook_id=notebook_id)
        raise HTTPException(status_code=e.status_code, detail=failure_message(e)) from e
    except HTTPException:
        raise
    except Exception as e:
        logger.error("chat_failed", error=str(e), notebook_id=notebook_id)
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
        raise
    except Exception as e:
        logger.error("chat_stream_failed", error=str(e), notebook_id=notebook_id)
        raise HTTPException(status_code=500, detail=failure_message(e))

    return StreamingResponse(
        _sse_frames(prepared),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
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
    return f"data: {json.dumps(event, ensure_ascii=False, separators=(',', ':'))}\n\n"


def _with_seq(event: dict, seq: int) -> dict:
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
        code = error_code_for(e)
        next_seq = seq + 1
        text = _frame(
            _with_seq(events.error(failure_message(e), code=code), next_seq)
        )
        seq = next_seq
        yield text
