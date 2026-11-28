"""闭集分类：把「这卷的题」对齐「这本笔记本已有的知识点」（P2 §5）。

## 为什么是闭集

试卷**不再自己造知识点**（§0）。每道题只能从这本笔记本已经提炼出来的点里挑，挑不出
就给空数组。所以「这道题考什么」这件事与课件那一套是同一个坐标系——跨源关联（同一套
点）正是这一单要的。

## 两个指纹，任一变化就重标

```
points_fingerprint    = 这本笔记本的知识点集合（新增一个点，旧题可能属于它）
questions_fingerprint = 这卷的题集（count + max(created_at)）
```

`questions_fingerprint` 不是锦上添花：重切会先删该卷旧题（`knowledge_point_evidence`
的映射行随之级联删掉）再插新题，而令牌行还在。只看点集的话「点集没变」会让触发查询
认为已标过——新题永远不标，题目路径静默退化成页路径，直到点集变化为止。

## 重标前先删旧映射

`ON CONFLICT DO NOTHING` 只增不减：第二次分类给出的一组不同的点时，条目会**并集**
到第一次上，一道题就挂了两份点。所以写之前先按「本卷 × 本笔记本」删一遍。

## 并发：笔记本级 advisory lock

两个套卡同时给同一份卷分类会双花调用，删/插还可能和课件提炼的 GC 交错。锁照
`file_points_service._store` 的口径：`pg_advisory_xact_lock(hashtext(notebook_id))`，
只覆盖写库那几毫秒（模型调用早在事务外跑完了）。

**重切与分类的并发不靠锁解决**：重切一份卷可能跨多本笔记本，一把笔记本锁表达不了。
正确解法是切题那边「同事务删令牌」——幂等靠令牌一致，不靠锁。

## 谁来触发

S5 之前唯一调用方是出题那条路（按题出题前先分类），那条路删了之后**没有任何自动
入口**——分类是把「已有的题」对齐「已有的点」，它自己不会因为上传而变得有意义。

所以触发点只有一个：**用户打开某份资料的知识点清单时**（
`GET /api/notebooks/{id}/files/{file_id}/knowledge-points`，见
`schedule_classify`）。理由是可推出来的：分类需要**两边都在**，题靠切题（上传后
后台跑）、点靠提炼（首次出题时跑），而「看知识点」是唯一同时需要这两边结果的动作
——那里要显示「这个点以前考过什么」。

**不做「出题时兜底分类」**：出题已经不看试卷了，把它拉回来只会重新耦合。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from datetime import datetime, timezone

import structlog
from sqlalchemy import text

from config import get_chat_client
from storage.database import get_session

logger = structlog.get_logger()

# 一次分类调用最多试几次（「坏 JSON 重试 1 次」= 首次 + 一次）
ATTEMPT_LIMIT = 2

# 分类并发：与切题/提炼同一个量级（3），另开一个数只会让上游同时收到更多请求
CLASSIFY_CONCURRENCY = 3

# 单份卷的分类预算（秒）：输入是题干前 80 字 × 十几道题，输出极短
CLASSIFY_BUDGET_S = 120.0

# 后台那一轮的总预算（秒）：这是**上界**，不是「每本笔记本都跑这么久」。逐卷还有
# `CLASSIFY_BUDGET_S` 各自收敛，所以给 10 分钟只是「别让它无限期挂着」。
BACKGROUND_BUDGET_S = 600.0

# 一次分类调用给多少 token（思考 + 正文共享）
_CLASSIFY_MAX_TOKENS = 8000

_TEMPERATURE = 0.0

# 未归类比例超过这个值就告警（接口据此给前端一行提示）
UNCLASSIFIED_ALERT_RATIO = 0.2

# 一道题最多挂几个点：再多就不像「这道题考什么」，而像「这题什么都考」
MAX_POINTS_PER_QUESTION = 3

# 题干进 prompt 时留多少字：分类只需要认出「这题在考什么」，全文会把 prompt 挤满
_STEM_CHARS = 80

_PROMPT = """这是一份中文试卷的题目清单，以及一本笔记本里已有的知识点。

知识点（只能从这里选）：
{points}

题目：
{questions}

请给每道题挑出它考的知识点，返回 JSON：
{{"mapping": [{{"number": 3, "sub": 2, "points": [7, 12]}}]}}

约束：
1. points 只能取上面给出的编号，不要编新的
2. 一道题最多 {limit} 个点；判断不了就给空数组
3. 一道题对不上任何知识点时也给空数组，不要强行匹配
4. 只返回 JSON，不要解释"""


class ClassifyUnavailable(RuntimeError):
    """这次分类没拿到可用结果（坏 JSON / 上游失败）。不标，交给下次。"""


def points_fingerprint(point_ids) -> str:
    """知识点集合的指纹（写侧读侧共用这一个函数）。

    为什么用**集合**而不是 count：换掉一个点（删一个、加一个）时 count 可能不变，
    而「这一题考的典故点被删了」正是要重标的理由。
    """
    joined = "|".join(sorted({str(point_id) for point_id in point_ids if point_id}))
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()[:16]


def questions_fingerprint(count: int, latest: object) -> str:
    """题集的指纹：`count + max(created_at)`。

    重切会删旧题插新题，`count` 往往不变，变的是新行的 `created_at`——所以两个都要。
    """
    stamp = ""
    if isinstance(latest, datetime):
        stamp = latest.astimezone(timezone.utc).isoformat()
    elif latest:
        stamp = str(latest)
    return hashlib.sha1(f"{int(count)}:{stamp}".encode("utf-8")).hexdigest()[:16]


def _parse_mapping(content: str | None) -> dict:
    """模型正文 → dict。**正文可能是 None**（思考烧光预算），判空必须带上 None。

    与切题那边同一段形状校验，但不共用函数：那一个的异常类型（ValidationError）会让
    这里的「重试一次」与出题的「重试三次」糊在一起，而这两条链的预算完全不同。
    """
    if content is None or not content.strip():
        raise ValueError("分类返回空正文")
    body = content.strip()
    if body.startswith("```"):
        body = body.strip("`")
        if body.startswith("json"):
            body = body[4:]
        body = body.strip()
    payload = json.loads(body)
    if not isinstance(payload, dict):
        raise ValueError("分类返回的不是 JSON 对象")
    return payload


def _normalized_mapping(
    payload: dict, *, known: set[int], by_key: dict[tuple[int, int], dict]
) -> dict[tuple[int, int], list[int]]:
    """模型的 mapping → `{(number, sub): [point_id…]}`，只留下**存在**的题与点。

    模型会给不存在的编号（题号看错、点号编一个），两者都必须挡掉：未知题号写不进
    映射（没有那一行），未知点号写进去就是一条指向空气的外键（会 23503）。
    """
    mapping: dict[tuple[int, int], list[int]] = {}
    for item in payload.get("mapping") or []:
        if not isinstance(item, dict):
            continue
        try:
            number = int(item.get("number"))
            sub = int(item.get("sub") or 0)
        except (TypeError, ValueError):
            continue
        key = (number, sub)
        if key not in by_key:
            continue
        picked: list[int] = []
        for raw in item.get("points") or []:
            try:
                point_id = int(raw)
            except (TypeError, ValueError):
                continue
            if point_id in known and point_id not in picked:
                picked.append(point_id)
        mapping[key] = picked[:MAX_POINTS_PER_QUESTION]
    return mapping


class ExamClassifyService:
    """一份卷在一本笔记本里的闭集分类。"""

    def __init__(self, session_factory=get_session) -> None:
        self._session = session_factory

    async def ensure_classified(
        self, *, notebook_id: str, file_ids: list[str], deadline_at: float
    ) -> dict[str, dict]:
        """给「这卷还没标过 / 标的是旧指纹」的卷做一次闭集分类。

        Returns:
            `{file_id: {"classified": n, "unclassified": m}}`，只包含这次真跑过的卷。
        """
        nid = _uuid_or_none(notebook_id)
        ids = [str(file_id) for file_id in file_ids if _uuid_or_none(file_id)]
        if nid is None or not ids:
            return {}

        points = await self._points(nid)
        points_fp = points_fingerprint(point["id"] for point in points.values())
        pending = await self._pending_files(nid, ids, points_fp)
        if not pending:
            return {}

        semaphore = asyncio.Semaphore(CLASSIFY_CONCURRENCY)
        results: dict[str, dict] = {}

        async def _one(file_id: str) -> None:
            async with semaphore:
                outcome = await self._classify_file(
                    notebook_id=nid,
                    file_id=file_id,
                    points=points,
                    points_fp=points_fp,
                    deadline_at=deadline_at,
                )
                if outcome is not None:
                    results[file_id] = outcome

        await asyncio.gather(*(_one(file_id) for file_id in pending), return_exceptions=True)
        logger.info(
            "exam_classify_done",
            notebook_id=str(nid),
            pending=len(pending),
            classified=len(results),
        )
        return results

    async def exam_files(self, notebook_id: str) -> list[str]:
        """这本笔记本里**切得出题**的试卷 id（`exam_layout='by_question'`）。

        为什么只认 `by_question`：按页切的卷没有 `exam_questions` 行，没有任何东西
        可以对齐知识点（`_pending_files` 里也是同一条判断）。
        """
        nid = _uuid_or_none(notebook_id)
        if nid is None:
            return []
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT f.id::text AS file_id
                          FROM files f
                          JOIN notebook_files nf ON nf.file_id = f.id
                         WHERE nf.notebook_id = :notebook_id
                           AND f.category = 'exam'
                           AND f.exam_layout = 'by_question'
                         ORDER BY f.original_filename, f.id
                        """
                    ),
                    {"notebook_id": nid},
                )
            ).scalars().all()
        return [row for row in rows if row]

    async def has_points(self, notebook_id: str) -> bool:
        """这本笔记本提炼过知识点没有。没有就不必分类：没有任何东西可对齐。

        不靠调用方判断是因为它得知道「分类需要点」，而那正是本服务的领域知识。
        """
        nid = _uuid_or_none(notebook_id)
        if nid is None:
            return False
        async with self._session() as session:
            return bool(
                (
                    await session.execute(
                        text(
                            "SELECT 1 FROM notebook_knowledge_points"
                            " WHERE notebook_id = :notebook_id LIMIT 1"
                        ),
                        {"notebook_id": nid},
                    )
                ).first()
            )

    # ------------------------------------------------------------------
    # 单卷
    # ------------------------------------------------------------------

    async def _classify_file(
        self,
        *,
        notebook_id: uuid.UUID,
        file_id: str,
        points: dict[int, dict],
        points_fp: str,
        deadline_at: float,
    ) -> dict | None:
        """一份卷：读题 → 调模型（坏 JSON 重试一次）→ advisory lock 里删旧映射再写。"""
        fid = uuid.UUID(file_id)
        questions = await self._questions(fid)
        if not questions:
            return None

        budget = min(deadline_at, time.monotonic() + CLASSIFY_BUDGET_S)
        mapping: dict[tuple[int, int], list[int]] | None = None
        for attempt in range(1, ATTEMPT_LIMIT + 1):
            try:
                payload = await self._ask_parsed(
                    points=points, questions=questions, deadline_at=budget
                )
                by_key = {
                    (int(question["number"]), int(question["sub_number"])): question
                    for question in questions
                }
                mapping = _normalized_mapping(
                    payload, known=set(points.keys()), by_key=by_key
                )
                break
            except Exception as exc:  # noqa: BLE001 —— 一次分类失败不该带走出题
                logger.warning(
                    "exam_classify_attempt_failed",
                    file_id=file_id,
                    attempt=attempt,
                    error=str(exc)[:200],
                )

        if mapping is None:
            # 坏 JSON / 上游失败：不标（令牌不写，下次还会试）
            logger.error("exam_classify_failed", file_id=file_id)
            return None

        unclassified = sum(1 for rows in mapping.values() if not rows)
        classified = len(mapping) - unclassified
        await self._store(
            notebook_id=notebook_id,
            file_id=fid,
            questions=questions,
            mapping=mapping,
            points=points,
            points_fp=points_fp,
            classified=classified,
            unclassified=unclassified,
        )
        total = classified + unclassified
        if total and unclassified / total > UNCLASSIFIED_ALERT_RATIO:
            # 卷子与课件对不上时用户该看到「这卷的题没对上几个知识点」，而不是一套
            # 看起来正常的题
            logger.warning(
                "exam_unclassified_high",
                file_id=file_id,
                classified=classified,
                unclassified=unclassified,
                ratio=round(unclassified / total, 2),
            )
        return {"classified": classified, "unclassified": unclassified}

    async def _ask_parsed(
        self,
        *,
        points: dict[int, dict],
        questions: list[dict],
        deadline_at: float,
    ) -> dict:
        """调一次模型并解析；两次都失败就抛（由调用方判「不标」）。"""
        prompt = _PROMPT.format(
            points="\n".join(
                f"[{number}] {point['name']}" for number, point in points.items()
            ),
            questions="\n".join(
                f"第 {question['number']} 题（第 {question['sub_number']} 问）："
                f"{(question['stem'] or '')[:_STEM_CHARS]}"
                for question in questions
            ),
            limit=MAX_POINTS_PER_QUESTION,
        )
        client = get_chat_client()
        content, finish_reason = await asyncio.to_thread(
            client.text_with_finish_reason,
            [{"role": "user", "content": prompt}],
            temperature=_TEMPERATURE,
            max_tokens=_CLASSIFY_MAX_TOKENS,
            deadline_at=deadline_at,
            stage="exam_classify",
        )
        logger.info(
            "exam_classify_call",
            questions=len(questions),
            points=len(points),
            finish_reason=finish_reason,
            content_len=len(content or ""),
        )
        return _parse_mapping(content)

    async def _store(
        self,
        *,
        notebook_id: uuid.UUID,
        file_id: uuid.UUID,
        questions: list[dict],
        mapping: dict[tuple[int, int], list[int]],
        points: dict[int, dict],
        points_fp: str,
        classified: int,
        unclassified: int,
    ) -> None:
        """一个事务：advisory lock → 删旧映射 → 插新映射 → 写令牌。

        「删旧映射」不能省：`ON CONFLICT DO NOTHING` 只增不减，第二次分类给出的一组
        不同的点会并集到第一次上，一道题就挂了两份点。
        """
        by_key = {
            (int(question["number"]), int(question["sub_number"])): question
            for question in questions
        }
        count, latest = await self._question_stats(file_id)
        questions_fp = questions_fingerprint(count, latest)
        now = datetime.now(timezone.utc)

        async with self._session() as session:
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                {"key": str(notebook_id)},
            )
            await session.execute(
                text(
                    """
                    DELETE FROM knowledge_point_evidence
                     WHERE exam_question_id IN (
                               SELECT id FROM exam_questions WHERE file_id = :file_id
                           )
                       AND point_id IN (
                               SELECT id FROM notebook_knowledge_points
                                WHERE notebook_id = :notebook_id
                           )
                    """
                ),
                {"file_id": file_id, "notebook_id": notebook_id},
            )

            for key, numbers in mapping.items():
                question = by_key.get(key)
                if question is None:
                    continue
                for number in numbers:
                    point = points.get(number)
                    if point is None:
                        continue
                    await session.execute(
                        text(
                            """
                            INSERT INTO knowledge_point_evidence
                                (id, point_id, chunk_id, exam_question_id, created_at)
                            VALUES (:id, :point_id, NULL, :question_id, :created_at)
                            ON CONFLICT (point_id, exam_question_id) DO NOTHING
                            """
                        ),
                        {
                            "id": uuid.uuid4(),
                            "point_id": point["id"],
                            "question_id": question["id"],
                            "created_at": now,
                        },
                    )

            await session.execute(
                text(
                    """
                    INSERT INTO exam_classifications
                        (notebook_id, file_id, points_fingerprint,
                         questions_fingerprint, classified_at, classified_count,
                         unclassified_count)
                    VALUES (:notebook_id, :file_id, :points_fingerprint,
                            :questions_fingerprint, :classified_at,
                            :classified_count, :unclassified_count)
                    ON CONFLICT (notebook_id, file_id) DO UPDATE SET
                        points_fingerprint = EXCLUDED.points_fingerprint,
                        questions_fingerprint = EXCLUDED.questions_fingerprint,
                        classified_at = EXCLUDED.classified_at,
                        classified_count = EXCLUDED.classified_count,
                        unclassified_count = EXCLUDED.unclassified_count
                    """
                ),
                {
                    "notebook_id": notebook_id,
                    "file_id": file_id,
                    "points_fingerprint": points_fp,
                    "questions_fingerprint": questions_fp,
                    "classified_at": now,
                    "classified_count": int(classified),
                    "unclassified_count": int(unclassified),
                },
            )
            await session.commit()

        logger.info(
            "exam_classified",
            file_id=str(file_id),
            notebook_id=str(notebook_id),
            classified=classified,
            unclassified=unclassified,
        )

    # ------------------------------------------------------------------
    # 读
    # ------------------------------------------------------------------

    async def _points(self, notebook_id: uuid.UUID) -> dict[int, dict]:
        """这本笔记本的知识点：`{整数编号: {"id": uuid, "name": 名字}}`。

        为什么给模型整数编号而不是 uuid：它只见过题干，没见过点的主键；让 30 位
        uuid 回显只会得到一堆编错的串。整数编号由服务端现编（按文档序），写库时再
        换回真正的 id。
        """
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT id, name FROM notebook_knowledge_points
                         WHERE notebook_id = :notebook_id
                         ORDER BY created_at, id
                        """
                    ),
                    {"notebook_id": notebook_id},
                )
            ).mappings().all()
        return {
            index: {"id": row["id"], "name": row["name"]}
            for index, row in enumerate(rows, start=1)
        }

    async def _pending_files(
        self, notebook_id: uuid.UUID, file_ids: list[str], points_fp: str
    ) -> list[str]:
        """哪些卷需要（重新）分类：没有令牌，或两个指纹有一个对不上。"""
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT f.id::text AS file_id,
                               f.exam_layout AS exam_layout,
                               c.points_fingerprint AS points_fingerprint,
                               c.questions_fingerprint AS questions_fingerprint
                          FROM files f
                          LEFT JOIN exam_classifications c
                            ON c.file_id = f.id AND c.notebook_id = :notebook_id
                         WHERE f.id = ANY(CAST(:file_ids AS uuid[]))
                        """
                    ),
                    {
                        "notebook_id": notebook_id,
                        "file_ids": list(file_ids),
                    },
                )
            ).mappings().all()

        pending: list[str] = []
        for row in rows:
            # 按页出的卷没有题，不需要分类（§5.1 的 `f.exam_layout = 'by_question'`）
            if row["exam_layout"] != "by_question":
                continue
            count, latest = await self._question_stats(uuid.UUID(row["file_id"]))
            current = questions_fingerprint(count, latest)
            if (
                row["points_fingerprint"] == points_fp
                and row["questions_fingerprint"] == current
            ):
                continue
            pending.append(row["file_id"])
        return pending

    async def _questions(self, file_id: uuid.UUID) -> list[dict]:
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT id, number, sub_number, stem, page_from
                          FROM exam_questions WHERE file_id = :file_id
                         ORDER BY number, sub_number
                        """
                    ),
                    {"file_id": file_id},
                )
            ).mappings().all()
        return [dict(row) for row in rows]

    async def _question_stats(self, file_id: uuid.UUID) -> tuple[int, object]:
        async with self._session() as session:
            row = (
                await session.execute(
                    text(
                        "SELECT count(*) AS count, max(created_at) AS latest "
                        "FROM exam_questions WHERE file_id = :file_id"
                    ),
                    {"file_id": file_id},
                )
            ).mappings().first()
        if row is None:
            return 0, None
        return int(row["count"] or 0), row["latest"]


def _uuid_or_none(value: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


# ----------------------------------------------------------------------
# 懒触发：知识点清单被打开时排一次分类
# ----------------------------------------------------------------------

# 后台任务的强引用集合。不持引用的话 CPython 会在任务还没跑完时把它连同 coroutine
# 一起 GC 回收（`quiz_generation_worker.py` 已经栽过一次）。完成后由 done 回调摘掉。
_BACKGROUND_TASKS: set[asyncio.Task] = set()


def _log_task_result(task: asyncio.Task) -> None:
    """done 回调：摘引用 + 取异常落日志（AGENTS.md 契约 6）。

    **必须 `task.exception()`**：后台任务没人 await，不取一次的话异常既不打印也不
    传播，只剩 asyncio 的 "Task exception was never retrieved"。
    """
    _BACKGROUND_TASKS.discard(task)
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logger.exception("exam_classify_crashed", error=str(error))


def schedule_classify(
    notebook_id: str, *, session_factory=None, deadline_at: float | None = None
) -> asyncio.Task | None:
    """用户打开知识点清单时把分类排到后台，立刻返回（不阻塞那个 GET）。

    为什么挂在「看知识点」上：分类需要**两边都在**——题靠切题（上传后后台跑），点靠
    提炼（首次出题时跑）。而「看知识点」是唯一同时需要这两边结果的动作：那里要显示
    「这个点以前考过什么」。挂在出题上是 S5 之前的样子，出题已经不看试卷了。

    Returns:
        建出来的任务；没有事件循环（同步脚本里直接调）时返回 None。
        测试可以 `await asyncio.gather(*_BACKGROUND_TASKS)` 等它跑完。
    """
    try:
        task = asyncio.create_task(
            _classify_in_background(
                notebook_id, session_factory=session_factory, deadline_at=deadline_at
            )
        )
    except RuntimeError:
        logger.warning("exam_classify_not_scheduled", notebook_id=str(notebook_id))
        return None
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_log_task_result)
    return task


async def _classify_in_background(
    notebook_id: str, *, session_factory=None, deadline_at: float | None
) -> None:
    """后台任务体：**自己开 session**（请求的 session 在响应结束时已经关了）。

    三层早退都是「这次没什么可标的」，不是失败：
    - 这本笔记本没有知识点：没有任何东西可对齐（分类是闭集选择）
    - 没有切得出题的卷：按页切的卷没有 `exam_questions` 行
    - 两个指纹都没变：`ensure_classified` 自己零调用返回（幂等的真正来源）
    """
    try:
        service = ExamClassifyService(session_factory or get_session)
        if not await service.has_points(notebook_id):
            logger.info("exam_classify_skipped_no_points", notebook_id=str(notebook_id))
            return
        file_ids = await service.exam_files(notebook_id)
        if not file_ids:
            logger.info("exam_classify_skipped_no_exams", notebook_id=str(notebook_id))
            return
        await service.ensure_classified(
            notebook_id=notebook_id,
            file_ids=file_ids,
            deadline_at=(
                deadline_at
                if deadline_at is not None
                else time.monotonic() + BACKGROUND_BUDGET_S
            ),
        )
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 —— 后台任务不能把异常留成一根静默的线索
        logger.exception("exam_classify_crashed", notebook_id=str(notebook_id))


# 进程级单例：无状态（只有一个 session 工厂）
exam_classify_service = ExamClassifyService()
