"""题目集 API 路由：5 个端点（其中两个生成任务端点已弃用）。

路由设计：
- POST /notebooks/{notebook_id}/quizzes/{quiz_id}/submit：提交答案
- GET /user/quiz-history：查看做题历史（全局，当前用户）
- GET /quizzes?difficulty=medium：按难度过滤题目
- POST /notebooks/{notebook_id}/quizzes/generate-job：**已弃用**，转发到 /api/quiz-sets
- GET /notebooks/{notebook_id}/quizzes/generate-job/{job_id}：**已弃用**，读套卡

权限检查：
- /user/quiz-history：忽略 user_id 参数，只返回当前用户
- /submit：检查笔记本访问权限
- /generate-job：检查笔记本访问权限

试题集的新接口在 api/quiz_sets.py。本文件保留旧路径只为兼容在用前端。
"""

from __future__ import annotations

from typing import Literal

import structlog
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth.dependencies import get_current_user
from exceptions import (
    BadRequestError,
    NotFoundException,
    ValidationError,
    PermissionException,
)
from services.quiz_set_service import quiz_set_service
from services.quiz_submission_service import quiz_submission_service
from workers.quiz_generation_worker import schedule_generation

logger = structlog.get_logger()

# 不带统一前缀：本文件的路由分属两个命名空间
# （/notebooks/{id}/quizzes/... 与全局的 /user/quiz-history、/quizzes），
# 用统一前缀会拼出 /api/notebooks/user/quiz-history，前端按规范调 /api/user/quiz-history 就 404。
router = APIRouter(tags=["quiz"])


# =========================================================================
# 请求 / 响应模型
# =========================================================================


class SubmitAnswerRequest(BaseModel):
    """提交答案的请求体。

    `user_answer` 必填（填空 / 简答就是它本身）；选择题可以再带 `option_index`，
    **两者给的冲突时以下标为准**（下标取到的那个选项才是用户真选的那个）。
    """

    user_answer: str
    time_spent_seconds: int
    # 选择题：用户在选项列表里点的第几项（0 起）。Q5b §4.1：
    # 服务层先判题型、再判 options 非空、再判界，每一步都是 400 而不是 500。
    option_index: int | None = None


class SubmitAnswerResponse(BaseModel):
    """提交答案的响应。

    `is_correct` **可空**（Q4）：要过模型的题（填空 / 简答）判卷失败时它是 NULL——那是
    「还没判出对错」，不是「答错了」。`judge_status` 说不清这一行现在是哪一种：`done`
    （有结论，选择题当场判完 / 填空与简答判出场了）或 `failed`（判卷失败，可以点重判）。

    `judge_verdict`（Q5b）是三档：`correct` / `partial` / `incorrect`，判卷失败时是
    NULL。界面按它分叉而不是按 `is_correct`——partial 落 `false`，展示上却是「小错」。

    `correct_answer` 可空：填空 / 简答只在判错时才给参考答案（判对 / partial / 判卷
    失败都是 null），选择题永远给。判据只有一份，在 `services/answer_visibility.py`。
    """

    is_correct: bool | None
    judge_status: str
    judge_verdict: str | None = None
    judge_reason: str | None = None
    correct_answer: str | None = None
    user_answer: str
    attempt_number: int
    quiz: dict  # { id, type, question, difficulty, options, explanation }


class QuizHistoryItem(BaseModel):
    """做题历史中的单条记录。

    `correct_answer` 可空（Q5b）：与提交响应同一张表——判对的填空 / 简答不给参考答案，
    `judge_verdict` 给出是哪一档（判卷失败的行是 null）。
    """

    quiz_id: str
    type: str
    question: str
    difficulty: str | None
    is_correct: bool
    judge_verdict: str | None = None
    user_answer: str
    correct_answer: str | None = None
    time_spent_seconds: int
    attempt_number: int
    created_at: str | None
    notebook_id: str


class QuizHistorySummary(BaseModel):
    """做题统计摘要。

    `unjudged_quizzes`（Q4）：有几道题的最后一作答还没判出来。它们不在
    `unique_quizzes` 里（统计只认 `judge_status='done'`），所以界面必须单独显示，
    否则「正确率 100%」与实际答过的题数对不上，用户会以为自己在全对。
    """

    total_attempts: int
    unique_quizzes: int
    total_correct: int
    overall_accuracy: float
    unjudged_quizzes: int = 0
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
            # 选择题的下标一路带到服务层：只有那里知道题型与 options 的形状
            option_index=req.option_index,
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
    """创建生成任务的请求体（**已弃用**，改用 POST /api/quiz-sets）。"""

    count: int  # 要生成多少道题
    # 难度没有了（§5）：老客户端还会带 `difficulty`，Pydantic 默认忽略多余字段，
    # 这里刻意不声明它——声明一个不生效的字段，下一个人会当它是功能。
    quiz_type: Literal["material_quiz", "past_exam_quiz"]
    topic: str | None = None  # 题目主题（可选）


class GenerateJobResponse(BaseModel):
    """创建生成任务的响应（**已弃用**）。"""
    job_id: str
    status: str
    created_at: str


# 旧 quiz_type ↔ 新 source 的对应：两张旧表的差异在 016 之后收敛到套卡上的 source。
# S5 只留 `material_quiz` 一条活路：`past_exam_quiz` 仍然要认（老客户端的请求得读到
# 一个说明原因的错误），由 `quiz_set_service.create` 判 400。
_SOURCE_BY_LEGACY_TYPE = {
    "material_quiz": "material",
    "past_exam_quiz": "past_exam",
}
_LEGACY_TYPE_BY_SOURCE = {v: k for k, v in _SOURCE_BY_LEGACY_TYPE.items()}

# 旧状态词表只有 4 个值，新状态机有 6 个。前端的轮询循环只在 completed / failed
# 上收工，回一个它不认识的词会让它一直转到 5 分钟超时，所以这里做一次映射：
# - partial → completed：这套题「生成结束了」，成功的那几道要展示出来；
#   progress.failed 仍如实报失败数，前端自己会显示「成功 x / 共 y」
# - interrupted → failed：旧词表没有「中断」，对前端就是一个失败的任务
_LEGACY_STATUS = {
    "pending": "pending",
    "running": "in_progress",
    "completed": "completed",
    "partial": "completed",
    "failed": "failed",
    "interrupted": "failed",
}


@router.post(
    "/notebooks/{notebook_id}/quizzes/generate-job",
    response_model=GenerateJobResponse,
    deprecated=True,
)
async def create_generation_job(
    notebook_id: str,
    req: GenerateJobRequest,
    current_user: str = Depends(get_current_user),
):
    """**已弃用**：请改用 `POST /api/quiz-sets`。

    内部直接转发到新语义：创建一张 pending 套卡并返回它的 id 当 job_id，生成交给
    后台 worker。之所以转发而不是回 410，是因为前端产物区目前仍在轮询这两个端点
    （`GET .../generate-job/{job_id}`），410 会把在用的界面直接打挂；转发让新旧
    前端都能跑，弃用信息由 OpenAPI 的 deprecated 标记与本文档承担。
    """
    if req.topic:
        # 套卡实体里没有 topic（规格 §2.1 的字段表），旧请求带的主题只能丢
        logger.warning(
            "legacy_generate_job_topic_ignored",
            notebook_id=notebook_id,
            topic=req.topic,
        )

    try:
        created = await quiz_set_service.create(
            notebook_id=notebook_id,
            user_id=current_user,
            requested_count=req.count,
            source=_SOURCE_BY_LEGACY_TYPE[req.quiz_type],
        )
        # 落库之后再排期：worker 起来第一件事就是按 id 读这张套卡
        schedule_generation(created["id"])
        return GenerateJobResponse(
            job_id=created["id"],
            status="pending",
            created_at=created["created_at"],
        )
    except PermissionException as e:
        raise HTTPException(status_code=403, detail=str(e))
    except NotFoundException as e:
        raise HTTPException(status_code=404, detail=str(e))
    except (BadRequestError, ValidationError) as e:
        # `past_exam_quiz` 走到服务层那条 400（「试卷已并入题库」）。不接住它的话
        # 会落到下面那个 `except Exception`，老客户端看到的是 500。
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
    """查询生成任务进度的响应（**已弃用**）。"""
    job_id: str
    status: str  # pending / in_progress / completed / failed（旧词表）
    progress: JobProgress
    quizzes: list[QuizItem]
    created_at: str
    completed_at: str | None


@router.get(
    "/notebooks/{notebook_id}/quizzes/generate-job/{job_id}",
    response_model=GenerateJobStatusResponse,
    deprecated=True,
)
async def get_generation_job_status(
    notebook_id: str,
    job_id: str,
    current_user: str = Depends(get_current_user),
):
    """**已弃用**：请改用 `GET /api/quiz-sets/{id}`。

    这里把套卡按旧响应形状渲染：job_id 就是套卡 id，progress 取套卡计数，
    status 按 `_LEGACY_STATUS` 映射回旧词表（映射理由见那张表上方）。
    job 不属于该笔记本、或不属于当前用户 → 404（不区分「存在但无权」）。
    """
    try:
        data = await quiz_set_service.detail(job_id, current_user)
        if data["notebook_id"] != notebook_id:
            raise NotFoundException("生成任务不存在")
        return GenerateJobStatusResponse(
            job_id=data["id"],
            status=_LEGACY_STATUS.get(data["status"], data["status"]),
            progress=JobProgress(
                total=data["requested_count"],
                completed=data["generated_count"],
                # `failed` 是「这一次跑失败了几道」，不是「还差几道」（R3 §4.2）：
                # 缺额看 `completed / total` 与 `error_message`，两者不许互相冒充。
                failed=data["failed_count"],
            ),
            quizzes=[
                QuizItem(
                    id=quiz["id"],
                    question=quiz["question"],
                    difficulty=quiz["difficulty"],
                    quiz_type=_LEGACY_TYPE_BY_SOURCE.get(data["source"], "material_quiz"),
                    options=quiz["options"],
                )
                for quiz in data["quizzes"]
            ],
            created_at=data["created_at"],
            completed_at=data["completed_at"],
        )
    except NotFoundException as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        logger.error("get_generation_job_status_error", error=str(e))
        raise HTTPException(status_code=500, detail="查询任务进度失败")
