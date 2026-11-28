"""试题集 API 路由：7 个端点（docs/quiz-set-design.md §4）。

形状按前端并行分支（`quizsets-frontend`）确认过的契约来，一处都不能顺手改：

```
GET    /api/quiz-sets?notebook_id=          → { quiz_sets: [实体] }
POST   /api/quiz-sets                       → 201 + 实体（status=pending）
GET    /api/quiz-sets/{id}                  → 实体 + quizzes + stats
PATCH  /api/quiz-sets/{id}                  → 实体（改标题）
POST   /api/quiz-sets/{id}/fill-failures    → 实体（补全/重试共用）
POST   /api/quiz-sets/{id}/duplicate        → 201 + **新建的套卡实体**
DELETE /api/quiz-sets/{id}                  → 204
```

## 错误码从哪来

状态码由服务层的异常决定，路由不自己拼：

- `BadRequestError` → 400（参数越界、状态不允许），规格 §4 明确要求 400
- `PermissionException` → 403（笔记本不是自己的）
- `NotFoundException` → 404（笔记本或套卡不存在；别人的套卡也按不存在处理）
- 成功创建 → 201

这些异常都继承 FastAPI 的 HTTPException，`middleware/error_handler.py` 会统一渲染成
`{code, message, trace_id}`，所以这里没有 try/except。

## 生成是异步的

`POST /api/quiz-sets` 落库后立刻返回 pending 实体，生成交给后台 worker：
本接口不等 LLM。`fill-failures` 同理，只做「能不能补」的校验并排期，
把套卡推成 running 的是 worker 那一次条件 UPDATE。
"""

from __future__ import annotations

from typing import Literal

import structlog
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from auth.dependencies import get_current_user
from services.quiz_generation_service import quiz_generation_service
from services.quiz_set_service import ensure_source_allowed, quiz_set_service
from services.quiz_submission_service import quiz_submission_service
from workers.quiz_generation_worker import schedule_generation

logger = structlog.get_logger()

router = APIRouter(prefix="/quiz-sets", tags=["quiz-sets"])

# 错误码由服务层异常决定（见文件头的「错误码从哪来」）。这里再写进 OpenAPI，
# 前端按文档生成类型时才能看到 400/403/404，而不是只看见 422。
_ERROR_RESPONSES = {
    400: {"description": "参数越界、当前状态不允许、资料不合法或没有可出题的资料"},
    403: {"description": "笔记本不属于当前用户"},
    404: {"description": "笔记本或试题集不存在（含他人的试题集）"},
    409: {"description": "当前状态不允许这个动作（例如重判一个已判完的作答）"},
}


# =========================================================================
# 请求 / 响应模型
# =========================================================================

# 真正能生成的题型。顺序决定轮转序列（`allowed[slot % len(allowed)]`），所以要固定、
# 可复现——乱序等于同一张卡重跑时题型分布会变。简答排在最后：只有用户勾了它才出现。
QUIZ_TYPES = ("single_choice", "fill_blank", "short_answer")


class CreateQuizSetRequest(BaseModel):
    """创建套卡：一次出题的全部入参。"""

    notebook_id: str
    requested_count: int
    # 难度**没有了**：Q1 把「按档位写 + 另一个模型判档」整条删掉（调研已证 LLM
    # 自评难度不可靠）。多传的字段刻意忽略（`extra="ignore"` 是 Pydantic 默认）：
    # 老客户端还带着它时不该 422，而响应侧仍保留这个字段（老卡有值、新卡 null），
    # 两侧不对称是有意的——请求侧留着它会让人当它是功能。
    #
    # `source` **不再接受**（S5）：出题只有课件一条路。字段留在枚举里、由服务层判
    # 400，是照 `quiz_types` 的先例——真删字段会让 Pydantic 先回 422，而规格要的是
    # 400 加上一句「试卷已并入题库」；删了字段则老客户端传 `source` 会被静默忽略，
    # 用户拿到一套课件题却以为在出试卷题。
    source: Literal["material", "past_exam"] = "material"
    # 这次出题用哪几份资料。省略/空 = 这本笔记本里全部可用的课件。
    # 它和右栏的 notebook_files.is_enabled 是两套开关：那个管问答检索范围
    # （全局），这个只管这一次出题（docs/quiz-gen-from-materials.md §2.1）
    file_ids: list[str] | None = None
    # 可选方向（如「第 3 章 LR 分析」）：只影响「优先覆盖哪个知识点」
    topic: str | None = None
    # 这套**允许**哪些题型（多选题列的语义：勾了什么就会出现什么）。
    # 省略/null = 选择 + 填空（Q4 只**放行**简答，不改默认：多一种题型就是每次判卷
    # 一次模型调用，那该由用户勾出来）；空列表 → 400。
    # 枚举里的三个值现在都能用：业务判定在服务层（§6.3），不在 Pydantic。
    quiz_types: list[Literal["single_choice", "fill_blank", "short_answer"]] | None = None


class RenameQuizSetRequest(BaseModel):
    """PATCH 只改标题。"""

    title: str


class QuizSetItem(BaseModel):
    """套卡实体（规格 §2.1 的字段，卡片渲染用）。"""

    id: str
    notebook_id: str
    title: str
    # 老卡有 `past_exam`（实测 2 张），新卡一律 `material`。这一列**不删**：做题时
    # 的 `quiz_type`、历史页的「试卷题」标签、卡片的默认标题都读它。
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
    # 出题用的资料 id（Q2 §5）：卡片按它查「这份资料的清单是不是正在现场提炼」，
    # 有进度就把「已生成 0/5」换成「正在整理这份资料的知识点（1/3）」
    source_file_ids: list[str] = []


class QuizSetListResponse(BaseModel):
    """产物区的列表响应。"""

    quiz_sets: list[QuizSetItem]


class QuizSetLatestAttempt(BaseModel):
    """该用户在这道题上的最后一次作答。

    `correct_answer` **可空**（Q5b）：选择题与「填空 / 简答判错」时才给参考答案，
    判对 / partial 一律 null。判据在 `services/answer_visibility.py`，与提交响应
    同一个口径——两处不一致，用户会看到「刷新前给了答案、刷新后没给」。

    `judge_status` / `judge_verdict` / `judge_reason` 是 Q5b 补上的三项：前端
    `api/quiz-sets.ts` 早就在读它们，后端不返回，刷新后判对的题就只剩一个绿勾。

    `is_correct` 可空（Q5c）：`judge_status='pending'`（正在判）与 `'failed'`
    （没判出来）都没有对错，前端靠状态区分三态，不能靠它。

    `stale`（Q5c §1.5）**由后端算**（判据在 `services/judge_scheduler.py`，常数
    `JUDGE_STALE_SECONDS` 只有那一份）：`failed` **恒为 true**（判卷已经失败退出，
    没人在接着判它，界面直接给「重判」）；`pending` 老过 60 秒才是「那一轮已经死了」，
    界面据此把「正在判卷…」换成「判卷可能卡住了」+「重判」，轮询也据此停下
    （不判断滞的话，被 kill 的行会让前端每 2 秒打一次接口直到关页面）。
    """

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
    """套卡里的题目（不带 correct_answer：作答前不给答案）。

    `latest_attempt` 是「这题答过没有」的唯一依据（null 即没答过）。页面刷新后
    靠它恢复结果面板，不再依赖前端内存里的上一次提交结果。
    `knowledge_point_id` 指向本响应里的 `knowledge_points`，老题是 null。
    `slot` 是这道题在套卡里的**绝对位置**（`quizzes.slot`，0 起）：题型由
    `slot % len(quiz_types)` 决定，接口不给这个数，轮转在 API 层就无法取证。
    可空与库列一致：回滚到 R2 之后插入的老行没有位置。

    `quiz_type` 是这道题**实际出的**题型（`quizzes.quiz_type`，迁移 030 起必填）：
    界面靠它选作答控件。曾经靠 `options.length > 0` 猜，简答题加进来之后猜不出来，
    因为 `fill_blank` 与 `short_answer` 的 `options` 都是 null。
    """

    id: str
    question: str
    difficulty: str | None = None
    quiz_type: str
    options: list[str] | None = None
    slot: int | None = None
    # 解析：**只在已作答时返回**（与 correct_answer 同一口径）。解析会说答案，作答前给
    # 就等于泄题
    explanation: str | None = None
    latest_attempt: QuizSetLatestAttempt | None = None
    knowledge_point_id: str | None = None
    # 页码可以含 null：DOCX 没有页，`source_pages` 与 `source_chunk_ids` 一样按证据
    # 下标一一对应、不做过滤（过滤会让后面的页码整体错位）
    source_pages: list[int | None] = []


class QuizSetReferenceQuestion(BaseModel):
    """这个知识点以前考过的一道真题（S5，只读参考，不参与出题）。

    与 `api/files.py` 的同名模型同一个口径：不带 `stem` / `answer`。
    """

    number: int
    sub_number: int
    page_from: int | None = None
    file_name: str | None = None


class QuizSetKnowledgePointItem(BaseModel):
    """这套覆盖的一个知识点（章节 + 短语，不给页码角标）。"""

    id: str
    file_id: str
    page: int | None = None
    chapter: str
    point: str
    # 这个知识点出自文件的第几节（0 起）。老知识点是 null（提炼时还没有节）；
    # 前端 Q1 不展示「第 N 节」，只给字段（§14 待评审第 7 条）
    section_idx: int | None = None
    # 笔记本级知识点那一行（`notebook_knowledge_points.id`）：参考题按它查。老行是 null
    point_id: str | None = None
    # 「这个点以前考过什么」：试卷切成题并标过之后才有值，永远不为它出题
    reference_questions: list[QuizSetReferenceQuestion] = []


class QuizSetStats(BaseModel):
    """按套统计。

    `attempted` / `correct` / `accuracy` 只按**最后一次已判的作答**算（Q5c §1.2）：
    正在判的那一题不进分母，否则每次提交都会看到正确率当场掉一截再弹回来。

    `judging` 与 `unjudged`（Q5c §1.4）**必须分开**：合成一个数的话，每次提交都会
    把正常在飞的那 2–10 秒闪成一次「未判」警报。

    - `judging`：最后一作答正在判（`pending` 且未滞留）的题数
    - `unjudged`：最后一作答是 `failed` 或滞留 `pending` 的题数

    两者都不进正确率的分子分母（024 的口径），但界面必须显示：5 题里 3 题判卷失败
    时，只写「正确率 2/2」会被读成「我答了 5 题全对」（施工单 §5）。
    """

    total: int
    attempted: int
    correct: int
    accuracy: float
    # 正在判的题数（pending 且未滞留）
    judging: int = 0
    # 最后一作答没有结论、也没有人在判它的题数（failed 或滞留 pending）
    unjudged: int = 0


class RegradeResponse(BaseModel):
    """重判一道填空 / 简答题的响应（与提交响应里判卷那几项同一个形状）。

    `correct_answer` / `judge_verdict` 是 Q5b 补上的（§1.2 的第四个出口）：
    「判卷失败 → 重判成判错 → 给答案」这条路径最该给答案，而老响应只有三个字段，
    前端渲染不出答案。`correct_answer` 按与提交响应同一张表分叉：判错才给。
    """

    is_correct: bool | None
    judge_status: str
    judge_verdict: str | None = None
    judge_reason: str | None = None
    correct_answer: str | None = None


class QuizSetDetail(QuizSetItem):
    """详情：卡片字段 + 题目列表 + 统计 + 这套覆盖的知识点。"""

    quizzes: list[QuizSetQuizItem]
    stats: QuizSetStats
    knowledge_points: list[QuizSetKnowledgePointItem] = []


# =========================================================================
# 路由
# =========================================================================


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
    # 先判来源、再校验资料：反过来的话，「一本没有课件的笔记本 + source=past_exam」
    # 会先报「没有可出题的课件」，用户看到的原因就不是真正的那一个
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
    # 落库之后再排期：worker 起来第一件事就是按 id 读这张套卡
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
