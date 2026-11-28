"""题目提交与历史查询服务：提交答案、记录历史、计算统计。

## 016 之后的口径

题目只有一张表 `quizzes`，归属套卡 `quiz_sets`；做题历史写 `quiz_id` 与冗余的
`set_id`（按套统计不用 JOIN）。旧的两个 FK 列还在库里（017 才删），新行不写它们。

## 判卷（Q4 起步，Q5c 起异步）

选择题不过模型：它有真正的标准答案，当场 `normalize_answer` 文本比较，
`judge_status='done'`。填空题与简答题都调模型（`services/quiz_judge_service.py`），
判不出来就落 `failed`、可以重判。

**Q5c 起提交不再等判卷**：事务 1 落一行 `judge_status='pending'` 就返回，模型调用
排进后台任务（`services/judge_scheduler.py`），判完在第二个短事务里回填。这样响应
永远是几十毫秒，不用把一次 10s 的模型调用挂在 HTTP 请求上。用户先看到「判卷中」，
轮询详情看到结论（前端 `QuizSetDetail.vue` 的轮询器）。

两个后果写在这里，因为它们是这份文件的结构约束：

1. **模型调用在事务外**：事务 1 落行、事务 2 回填，中间那段没有连接也没有事务；
2. **后台任务必须接住所有异常**：只接 `JudgeUnavailable` 的话，一个代码 bug 会让
   那行永远停在 `pending`（只有滞留 60s 后用户手点重判才能捞回来）。

## 判完才给什么（Q5b）

`user_quiz_history.correct_answer` 存的是**判卷用的参考答案**，不是「给用户看的答案」。
读侧要按 `judge_verdict` 分叉（三档落列，迁移 032）：选择题永远给；填空 / 简答只有
判错才给。判对 / partial 给了答案，等于把参考答案念给学生——分叉的判据只有一份，
在 `services/answer_visibility.py`，提交响应与历史列表都调它。

## 关键设计

1. attempt_number 由后端自动计算（不由前端传入）
2. 统计口径按「每题的最后一次尝试」（按 quiz_id 取 rn=1 的那条，分母是题数；
   total_attempts 仍是记录条数）。整体与按难度是同一条 SQL 的两个分组级，
   口径只写一处，就是下面那条 SQL（B 阶段的题目集规格已随 016 迁移一并废弃，
   指针不再保留；要改口径只改这一处）
3. 权限检查：/user/quiz-history 只返回当前用户的记录，忽略查询参数中的 user_id
4. `quiz_type` 参数保留作兼容：题型不再由「落在哪张表」决定，而是套卡的 `source`
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from functools import partial

import structlog
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from exceptions import (
    ConflictError,
    NotFoundException,
    ValidationError,
    PermissionException,
)
from services import judge_scheduler
from services.answer_text import normalize_answer
from services.answer_visibility import (
    SINGLE_CHOICE,
    reveals_answer,
    reveals_explanation,
)
from services.quiz_judge_service import (
    JudgeUnavailable,
    VERDICT_CORRECT,
    VERDICT_INCORRECT,
    VERDICT_PARTIAL,
    judge_answer,
    judge_verdict_to_result,
)
from storage.database import get_session
from storage.models import Notebook, Quiz, QuizSet, UserQuizHistory

logger = structlog.get_logger()

# 套卡来源 → 旧响应里的题型名。前端与旧接口都按这两个词渲染，不能改。
_LEGACY_TYPE_BY_SOURCE = {
    "material": "material_quiz",
    "past_exam": "past_exam_quiz",
}

# 唯一**不**过模型的题型。它有真正的标准答案，文本比较就够，也没有模糊地带；
# 其余（填空 / 简答）都要模型判——填空题的答案虽短，但「说得对」不等于「写得一样」。
# 常量本身在 `services/answer_visibility.py`：判卷口径（给不给答案）按它分叉，
# 那份口径要单独可测、被四个出口共用，定义只该有一处。

# 判卷失败时给学生看的那句话。落 `failed` 的行 `is_correct` 是 NULL，界面不能只说
# 「答错了」——那会把「没判出来」记成「答错」，而正确率又不统计它。
JUDGE_FAILED_REASON = "判卷失败，可点重判"

# 判卷状态机（024）：提交时写 pending（要模型判的题）或 done（选择当场判完），判完回填
# done，判不出来落 failed。**判卷状态字面量只有一份**，在 `services/judge_scheduler.py`；
# 这里沿用本地名字是为了让下面的 f-string / 比较读起来不用带前缀。
JUDGE_DONE = judge_scheduler.JUDGE_DONE
JUDGE_PENDING = judge_scheduler.JUDGE_PENDING
JUDGE_FAILED = judge_scheduler.JUDGE_FAILED


def _regradable(judge_status: str, judge_verdict: str | None) -> bool:
    """这一行还能不能重判（Q5b §3.1）。

    - `failed`：上次没判出来，当然能再判一次；
    - `partial`：判完了但「没答全」。不放行等于用户既看不到参考答案、也没有第二次
      机会——而重判正是这个档位唯一的补救入口；
    - `correct` / `incorrect`：已经有确定的结论，答案该给的也给过了，重判只会再买
      一次同样的模型调用（并发与钱的防线在 claim 那条 SQL 上，这里只是先读一次）。
    """
    return judge_status == JUDGE_FAILED or judge_verdict == VERDICT_PARTIAL


class QuizSubmissionService:
    """题目提交与历史查询的用例编排。"""

    def __init__(self, session_factory=get_session) -> None:
        self._session = session_factory

    async def submit_answer(
        self,
        notebook_id: str,
        quiz_id: str,
        quiz_type: str,  # "material_quiz" or "past_exam_quiz"（兼容参数，不再决定表）
        user_id: str,
        user_answer: str,
        time_spent_seconds: int,
        option_index: int | None = None,
    ) -> dict:
        """提交答案：记录历史、判断对错、自动计算 attempt_number。

        Args:
            notebook_id: 笔记本 ID（题目所属套卡必须挂在这本笔记本上）
            quiz_id: 题目 ID（quizzes.id）
            quiz_type: 兼容参数；题型现在由套卡的 source 决定，这里只做合法性校验
            user_id: 当前用户（来自 JWT）
            user_answer: 用户提交的答案
            time_spent_seconds: 用户花费的秒数
            option_index: 选择题「用户点了第几项」（0 起）。给了它就以下标为准
                （见下面那段顺序注释）；省略时回退成用 `user_answer` 文本比，
                老客户端照旧可用

        Returns:
            {
                "is_correct": bool | None,   # None = 还没结论（pending）或判卷失败
                "judge_status": "pending" | "done" | "failed",
                "judge_verdict": "correct" | "partial" | "incorrect" | None,
                                             # None = 还没结论（pending）
                                             # 或判卷失败（没有三档里的任何一档）
                "judge_reason": str | None,  # 部分正确时带「命中 2/3 条要点，缺：…」；
                                             # 判错且涉及数值时带「数值核对：…」
                "correct_answer": str | None,  # 按 §1.1 分叉：选择题永远给，
                                               # 填空/简答只有判错才给，其余 null
                "user_answer": str,
                "attempt_number": int,
                "quiz": {
                    "id": str,
                    "type": str,
                    "question": str,
                    "difficulty": str,
                    "options": list or None,
                    "explanation": str or None,  # 只有选择题给（填空的 explanation
                                                 # 是出题时的评分要点，贴回页面等于泄题）
                }
            }

        **要模型判的题（填空 / 简答）在这里只有「已提交」这一件事**：`judge_status`
        是 `pending`，判卷那几项全是 None。结论在后台任务里落库，用户从详情
        （`latest_attempt`）看到它，界面据此显示「判卷中」再换成结果。

        Raises:
            PermissionException: 套卡不属于当前用户
            NotFoundException: 笔记本、套卡或题目不存在
            ValidationError: 参数错误
        """
        if quiz_type not in _LEGACY_TYPE_BY_SOURCE.values():
            raise ValidationError(f"无效的题目类型：{quiz_type}")

        # ---- 事务 1：落一行作答、让客户端能立刻读到（要判卷的题是 pending）------
        async with self._session() as session:
            quiz = await session.get(Quiz, self._parse_uuid(quiz_id, "题目不存在"))
            if quiz is None:
                raise NotFoundException(f"题目不存在：{quiz_id}")

            quiz_set = await session.get(QuizSet, quiz.set_id)
            if quiz_set is None:
                raise NotFoundException(f"题目不存在：{quiz_id}")

            # 先判归属（403），再判笔记本对不对（404）：与改造前「先查笔记本权限
            # 再看题在不在」的顺序一致，跨账号探测拿到的仍是 403。
            if quiz_set.user_id != user_id:
                raise PermissionException(f"无权访问笔记本 {notebook_id}")
            if str(quiz_set.notebook_id) != str(notebook_id):
                raise NotFoundException(f"题目不存在：{quiz_id}")

            attempt_number = (
                await session.execute(
                    text(
                        """
                        SELECT COALESCE(MAX(attempt_number), 0)
                        FROM user_quiz_history
                        WHERE user_id = :user_id AND quiz_id = :quiz_id
                        """
                    ),
                    {"user_id": user_id, "quiz_id": quiz.id},
                )
            ).scalar() + 1

            # 判卷依据是**这一题实际出的题型**（`quizzes.quiz_type`，迁移 030），
            # 不再猜 options：填空与简答的 options 都是 NULL。
            # 只有选择题不过模型：它有真正的标准答案，文本比较就够，没有模糊地带。填空
            # 虽然答案短，但「说得对」不等于「写得一样」（同义词、另一种数值写法都算对）。
            needs_judge = quiz.quiz_type != SINGLE_CHOICE

            # ---- 选择题比下标（Q5b §4.1）：四步顺序写死，每一步都是 400 ---------
            # ① 先判题型：不碰 options——填空题 / 简答题的 options 是 NULL，
            #    先取长度就是 TypeError（500）
            if option_index is not None:
                if quiz.quiz_type != SINGLE_CHOICE:
                    raise ValidationError("只有选择题按选项下标提交")
                # ② 再判 options 是非空 list：脏数据（选择题却没有选项）也是 400
                pick_options = quiz.options
                if not isinstance(pick_options, list) or not pick_options:
                    raise ValidationError("这道题没有选项，不能按选项下标提交")
                # ③ 再判界
                if not 0 <= option_index < len(pick_options):
                    raise ValidationError(f"选项下标越界：{option_index}")
                # ④ 用户答案 = 选项原文：存库与回响应都用这个值（不是请求里那串字）。
                #    静默覆盖要留痕，否则「前端拿旧 options 渲染」这类 bug 永远看不见。
                picked = str(pick_options[option_index])
                logger.info(
                    "quiz_option_index_used",
                    quiz_id=str(quiz.id),
                    option_index=option_index,
                    option_count=len(pick_options),
                    text_matches=str(user_answer).strip() == picked,
                )
                user_answer = picked

            # correct_answer 024 起可空：读侧兜空串，不让 None.strip() 打成 500。
            # 需要模型判卷的题，这一列装的是**参考答案**，是判卷的输入，不做文本比较。
            correct_answer = (quiz.correct_answer or "").strip()
            user_answer_stripped = user_answer.strip()
            # 选择当场判：两侧走同一个归一化（剥选项前缀 / 全角转半角 / 去空白
            # 标点 / casefold）。改成文本全等时，prompt 示例教的 `options: ["A) …"]` +
            # 裸 correct_answer 会让「选中正确选项」被判错。
            is_correct = (
                None
                if needs_judge
                else normalize_answer(user_answer_stripped)
                == normalize_answer(correct_answer)
            )
            judge_status = JUDGE_PENDING if needs_judge else JUDGE_DONE
            # 三档（032）：选择题当场就知道是哪一档；要过模型的题先留 NULL，
            # 判完在事务 2 回填。**不能**从 is_correct 反推——partial 也落 false。
            judge_verdict: str | None = (
                None
                if needs_judge
                else (VERDICT_CORRECT if is_correct else VERDICT_INCORRECT)
            )

            row = UserQuizHistory(
                quiz_id=quiz.id,
                set_id=quiz_set.id,
                user_id=user_id,
                notebook_id=quiz_set.notebook_id,
                user_answer=user_answer,
                correct_answer=correct_answer,
                is_correct=is_correct,
                # 选择当场就是 done；要过模型的题先 pending，判完在事务 2 回填
                judge_status=judge_status,
                judge_verdict=judge_verdict,
                time_spent_seconds=time_spent_seconds,
                attempt_number=attempt_number,
                created_at=datetime.now(timezone.utc),
            )
            session.add(row)
            try:
                await session.commit()
            except IntegrityError as exc:
                # 已知债务（Q5c §7）：`attempt_number` 是「MAX+1」，两个请求同时算会
                # 算出同一个数，撞 `uq_user_quiz_history_quiz_attempt`。异步判卷让
                # 「手快点两下」更容易踩到，但改它要动事务结构，不在本单范围。
                # 这里只记一条能查的日志：以前这个 500 在日志里连一行都没有。
                logger.error(
                    "quiz_attempt_conflict",
                    user_id=user_id,
                    quiz_id=str(quiz.id),
                    attempt_number=attempt_number,
                    error=f"{type(exc).__name__}: {exc}",
                )
                raise

            history_id = row.id
            judge_reason: str | None = None
            quiz_payload = {
                "id": str(quiz.id),
                "type": _LEGACY_TYPE_BY_SOURCE.get(quiz_set.source, "material_quiz"),
                "question": quiz.question,
                "difficulty": quiz.difficulty,
                "options": quiz.options,
                # 解析只给选择题（Q5b §1.3）：填空 / 简答的 explanation 是**出题时的
                # 评分要点**，贴回页面等于泄题；这道题自己答完答错都不给。
                "explanation": (
                    quiz.explanation
                    if reveals_explanation(quiz.quiz_type, answered=True)
                    else None
                ),
            }
            question_text = quiz.question
            # 题型只在这一段（还持有 ORM 会话时）取一次：判卷 prompt 要按题型措辞，
            # 而事务外那个 session 已经关了，回头再读 `quiz.quiz_type` 是在赌没被 expire
            actual_quiz_type = quiz.quiz_type

        logger.info(
            "quiz_answer_submitted",
            user_id=user_id,
            quiz_id=quiz_payload["id"],
            attempt_number=attempt_number,
            is_correct=is_correct,
            judge_status=judge_status,
            judge_verdict=judge_verdict,
        )

        # ---- 事务外：填空 / 简答排后台判卷，**不等它** ------------------------
        # 排期失败（这一行已经在判）也照常返回 pending：读侧本来就要处理「没有结论」
        # 的那一档，多一条路径不会让它更差。`run` 传的是工厂，没排上时协程不会被创建。
        if needs_judge:
            judge_scheduler.schedule_judge(
                history_id=history_id,
                run=partial(
                    self._judge_and_store,
                    history_id=history_id,
                    quiz_id=quiz_payload["id"],
                    question=question_text,
                    reference_answer=correct_answer,
                    user_answer=user_answer_stripped,
                    quiz_type=actual_quiz_type,
                ),
            )

        return {
            # pending：结论还没有，对错未知。上一轮判过什么与这一次无关，不在这条
            # 路径上回填（详情接口按自己的两投影读最新一行）
            "is_correct": is_correct,
            "judge_status": judge_status,
            "judge_verdict": judge_verdict,
            "judge_reason": judge_reason,
            # 给不给参考答案按 §1.1 那张表分叉：选择题永远给；填空 / 简答只有判错才给。
            # 这一列在库里存着判卷用的参考答案，读侧不分叉就等于「判对也念答案」。
            # pending 的 `judge_verdict` 是 None，这里自然什么都不给。
            "correct_answer": (
                correct_answer
                if reveals_answer(actual_quiz_type, judge_verdict)
                else None
            ),
            "user_answer": user_answer,
            "attempt_number": attempt_number,
            "quiz": quiz_payload,
        }

    async def _judge_and_store(
        self,
        *,
        history_id: uuid.UUID,
        quiz_id: str,
        question: str,
        reference_answer: str,
        user_answer: str,
        quiz_type: str,
    ) -> dict:
        """判一道填空 / 简答并把结论落库：模型调用在事务外，回写走**第二个短事务**。

        三个失败面分开处理，别混：

        - 判不出来（`JudgeUnavailable`）→ `judge_status='failed'`、`is_correct` 留
          NULL。提交本身成功，用户看到「判卷失败，可点重判」。
        - **代码 bug / 别的异常**（`Exception`）→ 同样落 `failed`，并记
          `judge_task_crashed`。这条**必须**有：这个函数现在是后台任务，漏出去的异常
          只会让那一行永远停在 `pending`，等 60 秒后用户手点重判才有人发现。
        - 回写失败（库挂了）→ 异常照抛（关掉之后由 `judge_scheduler` 的完成回调记一条
          `judge_task_crashed`）。此时那一行还是 `pending`，读侧按「没有结论」处理。

        施工单 §2.4 的契约 3/4：结果与完成标记在**同一个事务**里写，且 `WHERE id=:id
        AND judge_status='pending'` 是持有条件——`rowcount=0` 说明这一行已经被别人
        改成终态（或已被重判接手），那就停手，不覆盖别人的结论。
        """
        try:
            verdict = await judge_answer(
                question=question,
                reference_answer=reference_answer,
                user_answer=user_answer,
                quiz_type=quiz_type,
            )
            is_correct, reason = judge_verdict_to_result(verdict)
            status = JUDGE_DONE
            judge_verdict: str | None = verdict.verdict
        except JudgeUnavailable as exc:
            is_correct, reason, status = None, JUDGE_FAILED_REASON, JUDGE_FAILED
            # 判卷失败没有「三档」里的任何一档：`judge_verdict` 留在 NULL，
            # 读侧据此不给答案（§1.1 最后一行）
            judge_verdict = None
            logger.warning(
                "quiz_judge_failed",
                quiz_id=quiz_id,
                history_id=str(history_id),
                quiz_type=quiz_type,
                error=str(exc),
            )
        except Exception as exc:  # noqa: BLE001 —— 代码 bug 不该变成幽灵 pending
            is_correct, reason, status = None, JUDGE_FAILED_REASON, JUDGE_FAILED
            judge_verdict = None
            logger.error(
                "judge_task_crashed",
                stage="judge",
                quiz_id=quiz_id,
                history_id=str(history_id),
                quiz_type=quiz_type,
                error=f"{type(exc).__name__}: {exc}",
            )

        async with self._session() as session:
            result = await session.execute(
                text(
                    """
                    UPDATE user_quiz_history
                       SET is_correct = :is_correct,
                           judge_reason = :reason,
                           judge_status = :status,
                           judge_verdict = :verdict
                     WHERE id = :id
                       AND judge_status = 'pending'
                    """
                ),
                {
                    "id": history_id,
                    "is_correct": is_correct,
                    "reason": reason,
                    "status": status,
                    "verdict": judge_verdict,
                },
            )
            await session.commit()
            stored = (result.rowcount or 0) > 0

        if not stored:
            # 持有条件没成立：这一行已经不是 pending（别人先写了终态、或用户重答了
            # 一次让新行接手）。不覆盖、不重试，只留一条能查的日志。
            logger.warning(
                "quiz_judge_write_skipped",
                quiz_id=quiz_id,
                history_id=str(history_id),
                quiz_type=quiz_type,
                judge_status=status,
            )
            return {
                "is_correct": is_correct,
                "judge_status": status,
                "judge_verdict": judge_verdict,
                "judge_reason": reason,
            }

        logger.info(
            "quiz_judged",
            quiz_id=quiz_id,
            history_id=str(history_id),
            quiz_type=quiz_type,
            judge_status=status,
            judge_verdict=judge_verdict,
            is_correct=is_correct,
        )
        return {
            "is_correct": is_correct,
            "judge_status": status,
            "judge_verdict": judge_verdict,
            "judge_reason": reason,
        }

    async def regrade(self, set_id: str, quiz_id: str, user_id: str) -> dict:
        """重判一道要过模型的题（填空 / 简答）：**先占在途位，再改状态，再调模型**。

        ```
        ① 读最新一行；`pending` 且不老 → 409「正在判卷」，**不调模型**
        ② 占住 judge_scheduler 的在途位；占不到 → 409「正在判卷」，**不调模型**
        ③ UPDATE 把行抢成本次重判的 pending（滞留 pending 也放行），抢不到 → 409
        ④ 拿到 claim 才调模型（10s）；回写是第三段短事务
        ```

        反例（先调模型再改状态）的两个代价：两个并发重判**各调一次模型**（双倍钱，
        而且两次结论可能不同、后写的赢）；409 也要等 10s 才回。

        **互斥物是在途集合，不是 CAS（Q5c §2.2）**：`_claim_for_regrade` 那条 UPDATE
        对**滞留 pending** 是彻底 no-op——行本来就是 pending，`judge_reason` /
        `judge_verdict` 也已经是 NULL，两个并发请求的条件都成立、都拿到 claim、各调
        一次模型。所以真正的锁是 `judge_scheduler.try_claim`，CAS 只剩「别覆盖别人刚
        写好的终态」这一层作用。

        **`pending` 分新鲜与滞留**：新鲜的是「后台任务正在判」，409；老过
        `JUDGE_STALE_SECONDS` 的是「那一轮已经死了」（进程被 kill / 任务被取消），
        它是这一行**唯一**的恢复入口，必须放行。

        **`partial` 也放行**（Q5b §3.1）：它是「没答全」，判完就锁死等于用户既看不到
        参考答案、也没有第二次机会。`incorrect` 不放行：那时答案已经给过了。
        """
        parsed_quiz_id = self._parse_uuid(quiz_id, "题目不存在")

        # ---- 读 + 归属校验（短事务，不加锁）-----------------------------------
        async with self._session() as session:
            quiz = await session.get(Quiz, parsed_quiz_id)
            if quiz is None or str(quiz.set_id) != str(set_id):
                raise NotFoundException(f"题目不存在：{quiz_id}")
            quiz_set = await session.get(QuizSet, quiz.set_id)
            if quiz_set is None or str(quiz_set.id) != str(set_id):
                raise NotFoundException(f"题目不存在：{quiz_id}")
            if quiz_set.user_id != user_id:
                raise PermissionException(f"无权访问试题集 {set_id}")
            # 选择题没有可重判的东西：它是当场文本比较判完的，`judge_status` 只会是
            # done，走不到下面；但先按题型挡一下，别让「重判选择题」变成一句
            # 「已经判完了」——那是两件不同的事。
            if quiz.quiz_type == SINGLE_CHOICE:
                raise ConflictError("选择题有标准答案，是当场判的，不需要重判")

            latest = (
                await session.execute(
                    text(
                        f"""
                        SELECT id, judge_status, judge_verdict,
                               (judge_status = 'failed'
                                OR (judge_status = 'pending'
                                    AND created_at <= {judge_scheduler.STALE_BEFORE_SQL})) AS stale
                          FROM user_quiz_history
                         WHERE user_id = :user_id AND quiz_id = :quiz_id
                         ORDER BY created_at DESC, attempt_number DESC
                         LIMIT 1
                        """
                    ),
                    {
                        "user_id": user_id,
                        "quiz_id": quiz.id,
                        **judge_scheduler.JUDGE_STALE_PARAMS,
                    },
                )
            ).mappings().first()
            if latest is None:
                raise NotFoundException("这道题还没有作答记录，没有可重判的判卷")

            # 「还在判」与「已经判完」是两件不同的事，409 的文案分开（用户据此决定
            # 是等一下再点，还是根本没有可重判的东西）
            if latest["judge_status"] == JUDGE_PENDING and not latest["stale"]:
                raise ConflictError("这道题正在判卷，稍等一下再试")
            if latest["judge_status"] == JUDGE_DONE and not _regradable(
                latest["judge_status"], latest["judge_verdict"]
            ):
                raise ConflictError("这道题已经判完了，不能重判")

            history_id = latest["id"]
            question_text = quiz.question
            reference_answer = (quiz.correct_answer or "").strip()
            actual_quiz_type = quiz.quiz_type

            # 学生答案以**那条记录**为准（用户可能已经改过题目？题不可改，但仍以
            # 记录为准：判卷的对象是那一次作答，不是当前题目）
            user_answer = (
                await session.execute(
                    text("SELECT user_answer FROM user_quiz_history WHERE id = :id"),
                    {"id": history_id},
                )
            ).scalar() or ""

        # ---- 占在途位：**这一步才是并发互斥**（见 docstring）-----------------
        if not judge_scheduler.try_claim(history_id):
            raise ConflictError("这道题正在判卷，稍等一下再试")
        try:
            # ---- claim：单语句 CAS，把行抢成本次重判的 pending ---------------
            if not await self._claim_for_regrade(history_id):
                # 走到这里说明读完之后这一行被改过（后台任务刚判完写成了终态，
                # 或者另一个请求抢到了）：两种都是 409，但都不能算「正在判」，
                # 所以文案不冒充某一种
                raise ConflictError("这道题的状态刚变了（已判完或正在判卷），不能重判")

            # ---- 事务外判卷 + 第三段短事务回写（与后台任务同一条路径）--------
            judged = await self._judge_and_store(
                history_id=history_id,
                quiz_id=str(quiz.id),
                question=question_text,
                reference_answer=reference_answer,
                user_answer=user_answer,
                quiz_type=actual_quiz_type,
            )
        finally:
            # 任何退出路径都要放掉在途位：异常路径漏放 = 这一行再也重判不了
            judge_scheduler.release(history_id)

        return {
            **judged,
            # 第四个出口也要按同一张表分叉（§1.2）：「failed → 重判成 incorrect →
            # 给答案」是最该给答案的那条路径，响应里没有它就是渲染不出来
            "correct_answer": (
                reference_answer
                if reveals_answer(actual_quiz_type, judged["judge_verdict"])
                else None
            ),
        }

    async def _claim_for_regrade(self, history_id: uuid.UUID) -> bool:
        """把一行 `failed` / `partial` / **滞留 pending** 抢成本次重判的 `pending`。

        抢不到返回 False，调用方立即 409、不调模型。并发下第二个请求会等在行锁上，
        锁一放开 `judge_status` 已经是 pending 且是新写入的（`judge_reason` /
        `judge_verdict` 被清空、`created_at` 没变但滞留谓词不再成立），条件不成立 →
        0 行。

        **这条 CAS 不是互斥物**：对滞留 pending 它本来是 no-op（行已是 pending、
        两个 NULL 本来也是 NULL——改动前后一模一样，`rowcount` 只因为条件成立才非
        0）。真正的锁是 `judge_scheduler` 的在途集合。这里写全条件是为了让「谁有资格
        写这一行」仍然能在一条语句里读出来，而不是靠调用方记得先判一遍。

        `judge_verdict` 同时清空：这次重判还没出结论，旧档位留着会让读侧在
        `pending` 期间依据一个已经作废的判断决定「给不给答案」。
        """
        async with self._session() as session:
            result = await session.execute(
                text(
                    f"""
                    UPDATE user_quiz_history
                       SET judge_status = 'pending',
                           judge_reason = NULL,
                           judge_verdict = NULL
                     WHERE id = :id
                       AND (judge_status = 'failed'
                            OR judge_verdict = 'partial'
                            OR (judge_status = 'pending'
                                AND created_at <= {judge_scheduler.STALE_BEFORE_SQL}))
                    """
                ),
                {
                    "id": history_id,
                    # 滞留门槛与详情 / 重判准入是同一个常量、同一个 DB 时钟
                    # （`judge_stale_seconds`），不在 SQL 里另写一个「60 秒」
                    **judge_scheduler.JUDGE_STALE_PARAMS,
                },
            )
            await session.commit()
            return (result.rowcount or 0) > 0

    async def get_user_quiz_history(
        self,
        user_id: str,
        notebook_id: str | None = None,
        difficulty: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict:
        """查询用户的做题历史（带统计）。

        权限：只返回当前用户的记录，忽略查询参数中的 user_id（防止越权）。
        口径：统计与列表都只认 `judge_status = 'done'` 的行；异步判卷的 `pending` /
        `failed` 行没有对错，算进去会把正确率算低（用户明明做了，分母涨、分子不动）。

        Args:
            user_id: 当前用户（来自 JWT），用于权限检查
            notebook_id: 筛选特定笔记本（可选）
            difficulty: 筛选特定难度（可选）：easy / medium / hard
            limit: 分页大小，默认 20，最大 100
            offset: 分页偏移，默认 0

        Returns:
            {
                "summary": {
                    "total_attempts": int,
                    "unique_quizzes": int,
                    "total_correct": int,
                    "overall_accuracy": float,
                    "by_difficulty": {
                        "easy": {...},
                        "medium": {...},
                        "hard": {...}
                    }
                },
                "history": [
                    {
                        "quiz_id": str,
                        "type": str,
                        "question": str,
                        "difficulty": str,
                        "is_correct": bool,
                        "user_answer": str,
                        "correct_answer": str,
                        "time_spent_seconds": int,
                        "attempt_number": int,
                        "created_at": str,
                        "notebook_id": str
                    }
                ],
                "pagination": {
                    "total": int,
                    "limit": int,
                    "offset": int
                }
            }
        """
        async with self._session() as session:
            limit = min(limit, 100)

            # 统计（含按难度）和列表必须用同一组筛选条件，否则「按难度筛」时
            # 卡片和列表会对不上；所以筛选片段只拼一次，两处共用同一份 params。
            #
            # 「已判」口径（024）拼进同一片段：`pending` / `failed` 的行既不是正确率的
            # 分子也不是分母——一次作答在判出结果之前没有「做对没做对」这件事。列表与
            # 分页 total 也走这一份，否则 total_attempts 会比列表长，前端按它翻页会翻空。
            #
            # 但「未判几题」是另一个问题，用**不带已判过滤**的 scope_sql 单独数（Q4）：
            # 不数它，界面会在「答了 5 题、3 题判卷失败」时只写「正确率 2/2」，用户读成
            # 「我全对」。两段筛选刻意分开写：往 filter_sql 里拼一个反条件会把它写坏。
            scope_sql = ""
            params = {"user_id": user_id}
            if notebook_id:
                scope_sql += " AND h.notebook_id = :notebook_id"
                params["notebook_id"] = uuid.UUID(notebook_id)

            if difficulty:
                scope_sql += " AND q.difficulty = :difficulty"
                params["difficulty"] = difficulty

            filter_sql = " AND h.judge_status = 'done'" + scope_sql

            # 所有查询都从 history 起手 JOIN quizzes / quiz_sets：
            # 题型与题目内容在合表之后只有这一个来源
            base_query = """
                SELECT
                    h.id,
                    h.quiz_id::text as quiz_id,
                    CASE WHEN s.source = 'past_exam' THEN 'past_exam_quiz'
                         ELSE 'material_quiz' END as quiz_type,
                    q.question,
                    q.difficulty,
                    -- 这一列决定「给不给参考答案」：选择题永远给，其余只有判错才给。
                    -- 别名不能叫 quiz_type：上面那个 CASE 已经占了同一个名字（旧接口的
                    -- 题型名），同名会让 mappings 取到后一个，把 `type` 变成 fill_blank。
                    q.quiz_type AS quiz_kind,
                    h.is_correct,
                    h.judge_verdict,
                    h.user_answer,
                    h.correct_answer,
                    h.time_spent_seconds,
                    h.attempt_number,
                    h.created_at,
                    h.notebook_id
                FROM user_quiz_history h
                JOIN quizzes q ON h.quiz_id = q.id
                JOIN quiz_sets s ON q.set_id = s.id
                WHERE h.user_id = :user_id
            """ + filter_sql

            # 1. 统计只发这一条 SQL：「整体」和「按难度」是同一次聚合的两个分组级，
            #    「每题只认最后一次」（rn = 1）的口径在窗口函数里只写一次。
            #    GROUPING SETS 的 () 出整体那行（空输入也出一行，COUNT 全 0），
            #    (difficulty) 出每个难度一行；GROUPING(difficulty) 用来区分整体
            #    那行——难度本身可能为 NULL，不能靠「difficulty 是 NULL」判断。
            #    COUNT(*) 是记录条数（total_attempts，也是分页 total），
            #    rn = 1 的那些才是题的条数（unique_quizzes，同一题做 3 次只算 1 道）。
            #    ORDER BY 里 created_at 相同时用 attempt_number 兜底，保证取到的
            #    是确定的最后一条。
            stats_query = (
                """
                WITH ranked AS (
                    SELECT
                        q.difficulty AS difficulty,
                        h.is_correct,
                        ROW_NUMBER() OVER (
                            PARTITION BY h.quiz_id
                            ORDER BY h.created_at DESC, h.attempt_number DESC
                        ) AS rn
                    FROM user_quiz_history h
                    JOIN quizzes q ON h.quiz_id = q.id
                    JOIN quiz_sets s ON q.set_id = s.id
                    WHERE h.user_id = :user_id
                """
                + filter_sql
                + """
                )
                SELECT
                    CASE WHEN GROUPING(difficulty) = 1 THEN NULL ELSE difficulty END AS difficulty,
                    GROUPING(difficulty) AS is_total,
                    COUNT(*) FILTER (WHERE rn = 1) AS unique_quizzes,
                    COUNT(*) FILTER (WHERE rn = 1 AND is_correct) AS correct,
                    COUNT(*) AS total_attempts
                FROM ranked
                GROUP BY GROUPING SETS ((), (difficulty))
                ORDER BY is_total DESC, difficulty
                """
            )
            summary_rows = (
                await session.execute(text(stats_query), params)
            ).mappings().fetchall()

            # 2. 整体那行：分母是题数，不是记录数
            overall = next(row for row in summary_rows if row["is_total"])
            total_attempts = overall["total_attempts"] or 0
            unique_quizzes = overall["unique_quizzes"] or 0
            total_correct = overall["correct"] or 0
            overall_accuracy = (
                round(total_correct / unique_quizzes, 3) if unique_quizzes > 0 else 0
            )

            # 3. 其余行是按难度，与整体同一批数据；total_attempts 报该难度下的
            #    记录数，前端要显示「4/7 对」。
            by_difficulty = {}
            for row in summary_rows:
                if row["is_total"]:
                    continue
                unique = row["unique_quizzes"] or 0
                correct = row["correct"] or 0
                by_difficulty[row["difficulty"] or "unknown"] = {
                    "total_attempts": row["total_attempts"] or 0,
                    "unique_quizzes": unique,
                    "correct": correct,
                    # 正确率分母是题数：同一道题反复做只影响记录数，不影响正确率
                    "accuracy": round(correct / unique, 3) if unique > 0 else 0.0,
                }

            # 3b. 未判的题数（Q4）：只看**最后一作答**判没判出来，与分子分母无关。
            #     它回答的是「还有几题没有结论」，界面必须显示，否则正确率会读成
            #     「我全对」（施工单 §5）。
            unjudged_quizzes = int(
                (
                    await session.execute(
                        text(
                            """
                            SELECT count(*)
                              FROM (
                                SELECT DISTINCT ON (h.quiz_id) h.judge_status
                                  FROM user_quiz_history h
                                  JOIN quizzes q ON h.quiz_id = q.id
                                  JOIN quiz_sets s ON q.set_id = s.id
                                 WHERE h.user_id = :user_id
                                """
                            + scope_sql
                            + """
                                 ORDER BY h.quiz_id, h.created_at DESC, h.attempt_number DESC
                              ) latest
                             WHERE latest.judge_status <> 'done'
                            """
                        ),
                        params,
                    )
                ).scalar()
                or 0
            )

            # 4. 获取完整历史列表（所有尝试，按时间 DESC）
            base_query += " ORDER BY h.created_at DESC LIMIT :limit OFFSET :offset"
            params["limit"] = limit
            params["offset"] = offset

            result = await session.execute(text(base_query), params)
            rows = result.mappings().fetchall()

            history = [
                {
                    "quiz_id": row["quiz_id"],
                    "type": row["quiz_type"],
                    "question": row["question"],
                    "difficulty": row["difficulty"],
                    "is_correct": row["is_correct"],
                    "judge_verdict": row["judge_verdict"],
                    "user_answer": row["user_answer"],
                    # 判对的填空 / 简答不给参考答案（Q5b §1.2 的第三个出口）：这一列在
                    # 库里存着判卷用的参考答案，无条件回就等于在历史页上念答案。
                    # 判错时才回；判卷失败的行 `judge_verdict` 是 NULL，同样不回。
                    "correct_answer": (
                        row["correct_answer"]
                        if reveals_answer(row["quiz_kind"], row["judge_verdict"])
                        else None
                    ),
                    "time_spent_seconds": row["time_spent_seconds"],
                    "attempt_number": row["attempt_number"],
                    "created_at": row["created_at"].isoformat() if row["created_at"] else None,
                    "notebook_id": str(row["notebook_id"]) if row["notebook_id"] else None,
                }
                for row in rows
            ]

            return {
                "summary": {
                    "total_attempts": total_attempts,
                    "unique_quizzes": unique_quizzes,
                    "total_correct": total_correct,
                    "overall_accuracy": overall_accuracy,
                    # 未判的题数：不在分子分母里，但要显示（见 3b 的注释）
                    "unjudged_quizzes": unjudged_quizzes,
                    "by_difficulty": by_difficulty,
                },
                "history": history,
                # 分页 total 与 total_attempts 同为记录条数（同一份筛选口径），
                # 前端翻页按记录数翻，才和「全部尝试」的列表长度一致。
                "pagination": {"total": total_attempts, "limit": limit, "offset": offset},
            }

    async def get_quizzes_by_difficulty(
        self,
        user_id: str,
        difficulty: str | None = None,
        notebook_id: str | None = None,
        limit: int = 10,
        offset: int = 0,
    ) -> dict:
        """按难度过滤题目（旧接口的形状，数据源已换成 quizzes + quiz_sets）。

        Args:
            user_id: 当前用户（用于权限检查笔记本）
            difficulty: 过滤难度（可选）：easy / medium / hard
            notebook_id: 过滤笔记本（可选）
            limit: 分页大小，默认 10，最大 100
            offset: 分页偏移，默认 0

        Returns:
            {
                "quizzes": [
                    {
                        "id": str,
                        "question": str,
                        "difficulty": str,
                        "quiz_type": str,
                        "options": list or None
                    }
                ],
                "pagination": {
                    "total": int,
                    "limit": int,
                    "offset": int
                }
            }
        """
        async with self._session() as session:
            limit = min(limit, 100)

            # 如果指定了笔记本，检查权限
            if notebook_id:
                notebook = await session.get(
                    Notebook, self._parse_uuid(notebook_id, "笔记本不存在")
                )
                if not notebook or notebook.user_id != user_id:
                    # 用项目统一的 PermissionException：越权时不能 500
                    raise PermissionException(f"无权访问笔记本 {notebook_id}")

            # 两张旧表的 UNION 已经不存在：一张 quizzes 按套卡归属筛选就够
            where_sql = "WHERE s.user_id = :user_id"
            params: dict = {"user_id": user_id}
            if notebook_id:
                where_sql += " AND s.notebook_id = :notebook_id"
                params["notebook_id"] = uuid.UUID(notebook_id)
            if difficulty:
                where_sql += " AND q.difficulty = :difficulty"
                params["difficulty"] = difficulty

            combined_query = f"""
                SELECT
                    q.id,
                    q.question,
                    q.difficulty,
                    CASE WHEN s.source = 'past_exam' THEN 'past_exam_quiz'
                         ELSE 'material_quiz' END as quiz_type,
                    q.options
                FROM quizzes q
                JOIN quiz_sets s ON q.set_id = s.id
                {where_sql}
                ORDER BY q.difficulty, q.id
                LIMIT :limit OFFSET :offset
            """
            rows = (
                await session.execute(
                    text(combined_query), {**params, "limit": limit, "offset": offset}
                )
            ).mappings().fetchall()

            quizzes = [
                {
                    "id": str(row["id"]),
                    "question": row["question"],
                    "difficulty": row["difficulty"],
                    "quiz_type": row["quiz_type"],
                    "options": row["options"],
                }
                for row in rows
            ]

            # 计算总数（用于分页）
            count_query = f"""
                SELECT COUNT(*) as total
                FROM quizzes q
                JOIN quiz_sets s ON q.set_id = s.id
                {where_sql}
            """
            total = (
                await session.execute(text(count_query), params)
            ).scalar() or 0

            return {
                "quizzes": quizzes,
                "pagination": {"total": total, "limit": limit, "offset": offset},
            }

    @staticmethod
    def _parse_uuid(value: str, message: str) -> uuid.UUID:
        """id 不是合法 UUID 时与「不存在」同义，不能让 500 泄露内部格式。"""
        try:
            return uuid.UUID(str(value))
        except (ValueError, AttributeError, TypeError):
            raise NotFoundException(message)


# 全局单例
quiz_submission_service = QuizSubmissionService()
