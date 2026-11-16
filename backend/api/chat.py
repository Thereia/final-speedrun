from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Literal
from agent.graph import graph
from agent.state import AgentState
from preferences.learner import PreferenceLearner
from langchain_core.messages import HumanMessage
import uuid
import structlog

logger = structlog.get_logger()
router = APIRouter(prefix="/chat", tags=["chat"])
learner = PreferenceLearner()


class ChatRequest(BaseModel):
    user_id: str = "default_user"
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
async def chat(req: ChatRequest):
    """
    多路径学习对话接口。
    
    - 路径 A：理解驱动（科普补强）
    - 路径 B：应试驱动（考点冲刺）
    - 路径 C：日常学习（讲解+练习）
    """
    session_id = req.session_id or str(uuid.uuid4())
    
    try:
        # 触发偏好学习（异步，不阻塞主流程）
        await learner.learn(
            user_id=req.user_id,
            user_message=req.message,
        )

        # 构建初始状态
        initial_state: AgentState = {
            "user_id": req.user_id,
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
