"""题目集 API 路由：5 个端点。

路由设计：
- POST /notebooks/{notebook_id}/quizzes/{quiz_id}/submit：提交答案
- GET /user/quiz-history：查看做题历史（全局，当前用户）
- GET /quizzes?difficulty=medium：按难度过滤题目
- POST /notebooks/{notebook_id}/quizzes/generate-job：创建异步生成任务
- GET /notebooks/{notebook_id}/quizzes/generate-job/{job_id}：查询生成进度

权限检查：
- /user/quiz-history：忽略 user_id 参数，只返回当前用户
- /submit：检查笔记本访问权限
- /generate-job：检查笔记本访问权限
"""

from __future__ import annotations

import asyncio
from typing import Literal

import structlog
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth.dependencies import get_current_user
from exceptions import (
    NotFoundException,
    ValidationError,
    PermissionException,
)
from services.quiz_generation_service import quiz_generation_service
from services.quiz_submission_service import quiz_submission_service

logger = structlog.get_logger()

# 不带统一前缀：本文件的路由分属两个命名空间
# （/notebooks/{id}/quizzes/... 与全局的 /user/quiz-history、/quizzes），
# 用统一前缀会拼出 /api/notebooks/user/quiz-history，前端按规范调 /api/user/quiz-history 就 404。
router = APIRouter(tags=["quiz"])


# =========================================================================
# 请求 / 响应模型
# =========================================================================


class SubmitAnswerRequest(BaseModel):
    """提交答案的请求体。"""
    user_answer: str
    time_spent_seconds: int


class SubmitAnswerResponse(BaseModel):
    """提交答案的响应。"""
    is_correct: bool
    correct_answer: str
    user_answer: str
    attempt_number: int
    quiz: dict  # { id, type, question, difficulty, options }


class QuizHistoryItem(BaseModel):
    """做题历史中的单条记录。"""
    quiz_id: str
    type: str
    question: str
    difficulty: str | None
    is_correct: bool
    user_answer: str
    correct_answer: str
    time_spent_seconds: int
    attempt_number: int
    created_at: str | None
    notebook_id: str


class QuizHistorySummary(BaseModel):
    """做题统计摘要。"""
    total_attempts: int
    unique_quizzes: int
    total_correct: int
    overall_accuracy: float
    by_difficulty: dict  # { easy, medium, hard }


class QuizHistoryResponse(BaseModel):
    """查询做题历史的响应。"""
    summary: QuizHistorySummary
    history: list[QuizHistoryItem]
    pagination: dict  # { total, limit, offset }


class QuizItem(BaseModel):
    """题目列表中的单条题目。"""
    id: str
    question: str
    difficulty: str | None
    quiz_type: str
    options: list[str] | None


class QuizzesResponse(BaseModel):
    """按难度过滤题目的响应。"""
    quizzes: list[QuizItem]
    pagination: dict


# =========================================================================
# 路由
# =========================================================================


@router.post("/notebooks/{notebook_id}/quizzes/{quiz_id}/submit", response_model=SubmitAnswerResponse)
async def submit_quiz_answer(
    notebook_id: str,
    quiz_id: str,
    req: SubmitAnswerRequest,
    quiz_type: Literal["material_quiz", "past_exam_quiz"] = "material_quiz",
    current_user: str = Depends(get_current_user),
):
    """提交题目答案：判断对错、记录历史、自动计算 attempt_number。

    查询参数：
    - quiz_type: "material_quiz" 或 "past_exam_quiz"（通常从前端通过请求头或隐含传入）

    权限检查：
    - 检查当前用户是否有权访问该笔记本

    返回：
    {
        "is_correct": bool,
        "correct_answer": str,
        "user_answer": str,
        "attempt_number": int,
        "quiz": {
            "id": str,
            "type": str,
            "question": str,
            "difficulty": str,
            "options": list or None
        }
    }
    """
    try:
        # quiz_type 由前端显式给出（默认 material_quiz）：两张题库表都能做，
        # 不能写死成 material_quiz，否则试卷题永远提交不了。
        result = await quiz_submission_service.submit_answer(
            notebook_id=notebook_id,
            quiz_id=quiz_id,
            quiz_type=quiz_type,
            user_id=current_user,
            user_answer=req.user_answer,
            time_spent_seconds=req.time_spent_seconds,
        )
        return SubmitAnswerResponse(**result)
    except PermissionException as e:
        raise HTTPException(status_code=403, detail=str(e))
    except NotFoundException as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error("submit_quiz_answer_error", error=str(e))
        raise HTTPException(status_code=500, detail="提交答案失败")


@router.get("/user/quiz-history", response_model=QuizHistoryResponse)
async def get_quiz_history(
    notebook_id: str | None = None,
    difficulty: str | None = None,
    limit: int = 20,
    offset: int = 0,
    current_user: str = Depends(get_current_user),
):
    """查询做题历史（带统计）。

    权限检查：
    - 只返回当前用户的记录
    - 忽略请求中的 user_id 参数（防止越权）

    查询参数：
    - notebook_id: 筛选特定笔记本（可选）
    - difficulty: easy / medium / hard（可选）
    - limit: 分页大小，默认 20，最大 100
    - offset: 分页偏移，默认 0

    返回：
    {
        "summary": {...},
        "history": [...],
        "pagination": {...}
    }
    """
    try:
        result = await quiz_submission_service.get_user_quiz_history(
            user_id=current_user,
            notebook_id=notebook_id,
            difficulty=difficulty,
            limit=limit,
            offset=offset,
        )
        return QuizHistoryResponse(**result)
    except PermissionException as e:
        raise HTTPException(status_code=403, detail=str(e))
    except NotFoundException as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error("get_quiz_history_error", error=str(e))
        raise HTTPException(status_code=500, detail="查询失败")


@router.get("/quizzes", response_model=QuizzesResponse)
async def list_quizzes(
    difficulty: str | None = None,
    notebook_id: str | None = None,
    limit: int = 10,
    offset: int = 0,
    current_user: str = Depends(get_current_user),
):
    """按难度过滤题目。

    查询参数：
    - difficulty: easy / medium / hard（可选）
    - notebook_id: 筛选特定笔记本（可选）
    - limit: 分页大小，默认 10，最大 100
    - offset: 分页偏移，默认 0

    权限检查：
    - 若指定 notebook_id，检查访问权限
    """
    try:
        result = await quiz_submission_service.get_quizzes_by_difficulty(
            user_id=current_user,
            difficulty=difficulty,
            notebook_id=notebook_id,
            limit=limit,
            offset=offset,
        )
        return QuizzesResponse(**result)
    except PermissionException as e:
        raise HTTPException(status_code=403, detail=str(e))
    except NotFoundException as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error("list_quizzes_error", error=str(e))
        raise HTTPException(status_code=500, detail="查询失败")


class GenerateJobRequest(BaseModel):
    """创建生成任务的请求体。"""
    count: int  # 要生成多少道题
    difficulty: Literal["easy", "medium", "hard"]
    quiz_type: Literal["material_quiz", "past_exam_quiz"]
    topic: str | None = None  # 题目主题（可选）


class GenerateJobResponse(BaseModel):
    """创建生成任务的响应。"""
    job_id: str
    status: str
    created_at: str


# asyncio 只对任务持弱引用：不自己留一份，正在跑的生成任务可能在 GC 时被回收，
# 表现为「job 一直 pending」。done 回调负责清理，避免集合无限增长。
_background_jobs: set[asyncio.Task] = set()


def _schedule_generation_job(job_id: str) -> None:
    """把真实生成排到后台；请求立刻返回 job_id 给前端轮询。

    生成要调 LLM（最多 6 次/题），同步等会把请求拖到分钟级。这里按函数名动态取
    worker 的 ``process_pending_job``，测试里可以整体换成空实现而不触发联网。
    """
    from workers import quiz_generation_worker

    try:
        task = asyncio.create_task(quiz_generation_worker.process_pending_job(job_id))
    except RuntimeError:
        # 没有事件循环（同步脚本里直接调本函数）→ 只能由调用方手动跑
        # process_pending_job(job_id)，任务仍留在 pending，可被轮询 worker 拾取
        logger.warning("quiz_generation_job_not_scheduled", job_id=job_id)
        return

    _background_jobs.add(task)

    def _done(finished: asyncio.Task) -> None:
        _background_jobs.discard(finished)
        # 后台任务的异常不会有人 await，必须在这里落日志，否则只会看到
        # "Task exception was never retrieved" 而不知道是哪个 job 挂了
        if not finished.cancelled() and finished.exception() is not None:
            logger.error(
                "quiz_generation_job_crashed",
                job_id=job_id,
                error=str(finished.exception()),
            )

    task.add_done_callback(_done)


@router.post("/notebooks/{notebook_id}/quizzes/generate-job", response_model=GenerateJobResponse)
async def create_generation_job(
    notebook_id: str,
    req: GenerateJobRequest,
    current_user: str = Depends(get_current_user),
):
    """创建异步题目生成任务。

    请求体：
    {
        "count": 10,
        "difficulty": "medium",
        "quiz_type": "material_quiz",
        "topic": "数据库 JOIN（可选）"
    }

    返回：
    {
        "job_id": "job-uuid",
        "status": "pending",
        "created_at": "2026-11-25T10:00:00Z"
    }

    权限检查：
    - 检查当前用户是否有权访问该笔记本（不存在 404、越权 403）
    """
    try:
        job = await quiz_generation_service.create_generation_job(
            notebook_id=notebook_id,
            user_id=current_user,
            count=req.count,
            difficulty=req.difficulty,
            quiz_type=req.quiz_type,
            topic=req.topic,
        )
        # 落库之后再调度：worker 起来第一件事就是按 id 查这条记录
        _schedule_generation_job(job["job_id"])
        return GenerateJobResponse(**job)
    except PermissionException as e:
        raise HTTPException(status_code=403, detail=str(e))
    except NotFoundException as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValidationError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error("create_generation_job_error", error=str(e))
        raise HTTPException(status_code=500, detail="创建生成任务失败")


class JobProgress(BaseModel):
    """生成任务的进度。"""
    total: int
    completed: int
    failed: int


class GenerateJobStatusResponse(BaseModel):
    """查询生成任务进度的响应。"""
    job_id: str
    status: str  # pending / in_progress / completed / failed
    progress: JobProgress
    quizzes: list[QuizItem]
    created_at: str
    completed_at: str | None


@router.get("/notebooks/{notebook_id}/quizzes/generate-job/{job_id}", response_model=GenerateJobStatusResponse)
async def get_generation_job_status(
    notebook_id: str,
    job_id: str,
    current_user: str = Depends(get_current_user),
):
    """查询异步题目生成任务的进度。

    返回：
    {
        "job_id": "job-uuid",
        "status": "in_progress",
        "progress": {
            "total": 10,
            "completed": 7,
            "failed": 0
        },
        "quizzes": [
            {
                "id": "quiz-uuid",
                "question": "...",
                "difficulty": "medium",
                "quiz_type": "material_quiz",
                "options": null
            }
        ],
        "created_at": "2026-11-25T10:00:00Z",
        "completed_at": null
    }

    权限检查：
    - job 不属于该笔记本、或不属于当前用户 → 404（不区分「存在但无权」）
    """
    try:
        job = await quiz_generation_service.get_generation_job(
            notebook_id=notebook_id,
            job_id=job_id,
            user_id=current_user,
        )
        return GenerateJobStatusResponse(**job)
    except NotFoundException as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error("get_generation_job_status_error", error=str(e))
        raise HTTPException(status_code=500, detail="查询任务进度失败")
