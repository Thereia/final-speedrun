
from __future__ import annotations

from typing import Literal

import structlog
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from modules.auth.gate import get_current_user
from modules.quiz.generation import quiz_generation_service
from modules.quiz.set_service import ensure_source_allowed, quiz_set_service
from modules.quiz.submission import quiz_submission_service
from workers.quiz_generation_worker import schedule_generation

logger = structlog.get_logger()

router = APIRouter(prefix="/quiz-sets", tags=["quiz-sets"])

_ERROR_RESPONSES = {
    400: {"description": "参数越界、当前状态不允许、资料不合法或没有可出题的资料"},
    403: {"description": "笔记本不属于当前用户"},
    404: {"description": "笔记本或试题集不存在（含他人的试题集）"},
    409: {"description": "当前状态不允许这个动作（例如重判一个已判完的作答）"},
}



QUIZ_TYPES = ("single_choice", "fill_blank", "short_answer")


class CreateQuizSetRequest(BaseModel):

    notebook_id: str
    requested_count: int
    source: Literal["material", "past_exam"] = "material"
    file_ids: list[str] | None = None
    topic: str | None = None
    quiz_types: list[Literal["single_choice", "fill_blank", "short_answer"]] | None = None


class RenameQuizSetRequest(BaseModel):

    title: str


class QuizSetItem(BaseModel):

    id: str
    notebook_id: str
    title: str
    source: str
    difficulty: str | None = None
    requested_count: int
    generated_count: int
    failed_count: int
    status: str
    origin: str
    error_message: str | None = None
    auto_retries_used: int = 0
    created_at: str | None = None
    started_at: str | None = None
    completed_at: str | None = None
    source_file_ids: list[str] = []


class QuizSetListResponse(BaseModel):

    quiz_sets: list[QuizSetItem]


class QuizSetLatestAttempt(BaseModel):

    user_answer: str
    correct_answer: str | None = None
    is_correct: bool | None
    judge_status: str | None = None
    judge_verdict: str | None = None
    judge_reason: str | None = None
    attempt_number: int
    created_at: str
    stale: bool = False


class QuizSetQuizItem(BaseModel):

    id: str
    question: str
    difficulty: str | None = None
    quiz_type: str
    options: list[str] | None = None
    slot: int | None = None
    explanation: str | None = None
    latest_attempt: QuizSetLatestAttempt | None = None
    knowledge_point_id: str | None = None
    source_pages: list[int | None] = []


class QuizSetReferenceQuestion(BaseModel):

    number: int
    sub_number: int
    page_from: int | None = None
    file_name: str | None = None


class QuizSetKnowledgePointItem(BaseModel):

    id: str
    file_id: str
    page: int | None = None
    chapter: str
    point: str
    section_idx: int | None = None
    point_id: str | None = None
    reference_questions: list[QuizSetReferenceQuestion] = []


class QuizSetStats(BaseModel):

    total: int
    attempted: int
    correct: int
    accuracy: float
    judging: int = 0
    unjudged: int = 0


class RegradeResponse(BaseModel):

    is_correct: bool | None
    judge_status: str
    judge_verdict: str | None = None
    judge_reason: str | None = None
    correct_answer: str | None = None


class QuizSetDetail(QuizSetItem):

    quizzes: list[QuizSetQuizItem]
    stats: QuizSetStats
    knowledge_points: list[QuizSetKnowledgePointItem] = []




@router.get("", response_model=QuizSetListResponse, responses=_ERROR_RESPONSES)
async def list_quiz_sets(
    notebook_id: str = Query(..., description="按笔记本取套卡（产物区唯一数据源）"),
    current_user: str = Depends(get_current_user),
):
    """这本笔记本的全部套卡，新的在前。

    `notebook_id` 必填：产物区永远按笔记本渲染，跨笔记本的列表不属于本接口。
    """
    sets = await quiz_set_service.list_for_notebook(notebook_id, current_user)
    return QuizSetListResponse(quiz_sets=[QuizSetItem(**item) for item in sets])


@router.post("", status_code=201, response_model=QuizSetItem, responses=_ERROR_RESPONSES)
async def create_quiz_set(
    req: CreateQuizSetRequest,
    current_user: str = Depends(get_current_user),
):
    """创建套卡并立刻返回 pending 实体；生成交给后台。

    返回后实体已在库里且 `status=pending`，前端可以直接渲染灰卡再轮询列表。

    `file_ids` 的合法性（越权/未启用/没向量/试卷 → 400）在**落库之前**校验，
    校验通过后解析出的「这次真正要用的文件」才写进套卡：出题范围是这张卡的属性，
    worker 只认库里的那一份，不认请求。

    `source` 只认 `material`（S5）：老客户端还在传它时先记一条
    `quiz_set_source_ignored`，再交给服务层判 400。留着这条日志是因为「还有人在传
    已下线的东西」只能从日志里看见——响应体里的 400 说明不了是谁。
    """
    if "source" in req.model_fields_set:
        logger.info(
            "quiz_set_source_ignored",
            notebook_id=req.notebook_id,
            source=req.source,
        )
    ensure_source_allowed(req.source)
    resolved_file_ids = await quiz_generation_service.validate_file_ids(
        notebook_id=req.notebook_id,
        user_id=current_user,
        file_ids=req.file_ids,
    )
    created = await quiz_set_service.create(
        notebook_id=req.notebook_id,
        user_id=current_user,
        requested_count=req.requested_count,
        source=req.source,
        quiz_types=req.quiz_types,
        file_ids=resolved_file_ids,
        topic=req.topic,
    )
    schedule_generation(created["id"])
    return QuizSetItem(**created)


@router.get("/{set_id}", response_model=QuizSetDetail, responses=_ERROR_RESPONSES)
async def get_quiz_set(
    set_id: str,
    current_user: str = Depends(get_current_user),
):
    """套卡详情：卡片字段 + 题目列表 + 按套统计 + 这套覆盖的知识点。

    正确率只认每题最后一次尝试；`knowledge_points` 是这张卡从勾选资料里提炼出的
    知识点清单（凭常识出的老卡没有知识点，返回空数组）。
    """
    data = await quiz_set_service.detail(set_id, current_user)
    quizzes = data["quizzes"]
    stats = data["stats"]
    knowledge_points = data.get("knowledge_points") or []
    fields = {
        key: value
        for key, value in data.items()
        if key not in ("quizzes", "stats", "knowledge_points")
    }
    return QuizSetDetail(
        **fields,
        quizzes=[QuizSetQuizItem(**item) for item in quizzes],
        stats=QuizSetStats(**stats),
        knowledge_points=[
            QuizSetKnowledgePointItem(**item) for item in knowledge_points
        ],
    )


@router.patch("/{set_id}", response_model=QuizSetItem, responses=_ERROR_RESPONSES)
async def rename_quiz_set(
    set_id: str,
    req: RenameQuizSetRequest,
    current_user: str = Depends(get_current_user),
):
    """改标题。标题自动生成（如「课件自测 · 11-25 22:03」），用户可改。"""
    return QuizSetItem(**await quiz_set_service.rename(set_id, current_user, req.title))


@router.post("/{set_id}/fill-failures", response_model=QuizSetItem, responses=_ERROR_RESPONSES)
async def fill_failed_quizzes(
    set_id: str,
    current_user: str = Depends(get_current_user),
):
    """补全失败的题（`partial` / `failed` / `interrupted` 可用）。

    前端的「补全」与「重试」都打这个端点：规格 §4 只有这一个动作端点。
    只补**空着的位置**（`quizzes.slot` 里 `0 … requested_count-1` 没被占的那些），
    已成功的题不重出。「还缺几道」不由任何计数列算。

    返回当前实体；状态要等 worker 抢到卡才变成 running，前端按 2 秒轮询列表即可。
    """
    summary = await quiz_set_service.fill_failures(set_id, current_user)
    schedule_generation(summary["id"])
    return QuizSetItem(**summary)


@router.post("/{set_id}/duplicate", status_code=201, response_model=QuizSetItem, responses=_ERROR_RESPONSES)
async def duplicate_quiz_set(
    set_id: str,
    current_user: str = Depends(get_current_user),
):
    """重练：复制题目成一张新套卡（不调 LLM），返回**新建的那张**。

    响应体就是新卡实体，前端直接把它插进列表；题目是新的行 id，所以两套的
    做题历史各自独立。
    """
    return QuizSetItem(**await quiz_set_service.duplicate(set_id, current_user))


@router.post(
    "/{set_id}/quizzes/{quiz_id}/regrade",
    response_model=RegradeResponse,
    responses=_ERROR_RESPONSES,
)
async def regrade_quiz(
    set_id: str,
    quiz_id: str,
    current_user: str = Depends(get_current_user),
):
    """重判一道要过模型的题（填空 / 简答，施工单 §4.4）。

    三个失败面各有各的状态码：

    - 404：题目不在这一套里、或这题还没作答（没有可重判的记录）
    - 409：已经判完了，或者**正有一个请求在判**（claim 没抢到）。这条路径**不调
      模型**、立即返回，所以用户点两下不会买两次单
    - 200：判出了结论；判不出来也是 200，响应里 `judge_status='failed'`，此时
      `is_correct` 是 null（「没判出对错」不是「答错了」）

    选择题不走这个端点：它有标准答案，提交时就文本比较判完了，没有可重判的东西。
    """
    return RegradeResponse(
        **await quiz_submission_service.regrade(set_id, quiz_id, current_user)
    )


@router.delete("/{set_id}", status_code=204, responses=_ERROR_RESPONSES)
async def delete_quiz_set(
    set_id: str,
    current_user: str = Depends(get_current_user),
):
    """删套卡；题目与做题历史由外键级联删除，不留孤儿统计。"""
    await quiz_set_service.delete(set_id, current_user)
