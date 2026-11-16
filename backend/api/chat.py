from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Literal
from agent.graph import graph
from agent.state import AgentState
from auth.dependencies import get_current_user
from cache.keys import SESSION_UID_KEY, SESSION_UID_TTL
from exceptions import PermissionException
from preferences.learner import PreferenceLearner
from langchain_core.messages import HumanMessage
from storage.redis_client import get_redis
import uuid
import structlog

logger = structlog.get_logger()
router = APIRouter(prefix="/chat", tags=["chat"])
learner = PreferenceLearner()


class ChatRequest(BaseModel):
    # 归属人不再从请求体读取：一律取 JWT 里的 username，避免越权访问他人会话
    session_id: str = ""
    message: str
    learning_path: Literal["A", "B", "C"] = "C"
    # 限定检索范围的文档 ID，None 表示全量
    document_ids: list[str] | None = None


class ChatResponse(BaseModel):
    session_id: str
    response: str
    knowledge_points: list[str] = []
    selected_tools: list[str] = []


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
    session_id = req.session_id or str(uuid.uuid4())

    owner_key = SESSION_UID_KEY.format(session_id=session_id)
    try:
        redis = await get_redis()
        if req.session_id:
            cached_uid = await redis.get(owner_key)
            if cached_uid is not None:
                # Redis 客户端配了 decode_responses=True，正常拿到 str；
                # 兼容测试/自定义客户端的 bytes 返回值
                owner = cached_uid.decode() if isinstance(cached_uid, bytes) else str(cached_uid)
                if owner != current_user:
                    raise PermissionException("session 不属于当前用户")
        await redis.setex(owner_key, SESSION_UID_TTL, current_user)
    except PermissionException:
        raise
    except Exception as exc:
        # 会话归属缓存不可用时放行：与缓存层一致，不因 Redis 抖动让对话整体 5xx
        logger.warning(
            "session_owner_cache_unavailable", error=str(exc), session_id=session_id
        )

    try:
        # 触发偏好学习（异步，不阻塞主流程）；带上会话 id 让 LLM 请求归入同一会话
        await learner.learn(
            user_id=current_user,
            user_message=req.message,
            session_id=session_id,
        )

        # 构建初始状态
        initial_state: AgentState = {
            "user_id": current_user,
            "session_id": session_id,
            "learning_path": req.learning_path,
            "document_ids": req.document_ids,
            "messages": [HumanMessage(content=req.message)],
            "retrieved_context": [],
            "knowledge_points": [],
            "understanding_gaps": [],
            "exam_points": [],
            "selected_tools": [],
            "tool_results": [],
            "user_preference": {},
            "final_response": "",
            "retry_count": 0,
        }

        # 运行 Agent（thread_id 对应会话，支持跨请求状态恢复）
        config = {"configurable": {"thread_id": session_id}}
        result = await graph.ainvoke(initial_state, config=config)

        return ChatResponse(
            session_id=session_id,
            response=result.get("final_response", ""),
            knowledge_points=result.get("knowledge_points", []),
            selected_tools=result.get("selected_tools", []),
        )

    except Exception as e:
        logger.error("chat_failed", error=str(e), session_id=session_id)
        raise HTTPException(status_code=500, detail=f"对话失败: {str(e)}")
