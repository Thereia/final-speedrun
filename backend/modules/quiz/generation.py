
from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from datetime import datetime, timedelta, timezone

import structlog
from sqlalchemy import select

from config import get_chat_client
from domain import FILE_CATEGORY_MATERIAL
from exceptions import (
    BadRequestError,
    DeadlineExceeded,
    NotFoundException,
    PermissionException,
    UpstreamError,
    ValidationError,
)
from modules.quiz import selection as point_selection
from modules.chat.answer_text import normalize_answer, normalize_question
from modules.quiz.set_service import LeaseLost
from storage.database import get_session
from storage.models import Notebook, Quiz, QuizSet, QuizSetKnowledgePoint
from modules.quiz.set_repository import QuizSetRepository

logger = structlog.get_logger()


class DuplicateQuizError(Exception):

    def __init__(
        self,
        message: str,
        *,
        question: str = "",
        existing_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.question = question
        self.existing_id = existing_id



_DEFAULT_TOPIC = "数据库系统"

_QUIZ_PROMPT_TEMPLATE = """生成一道 {topic_hint} 题目。
{knowledge_point_block}{evidence_block}{blocked_block}{avoid_block}
要求：
{requirement_block}{grounding_requirement}{example_block}现在生成题目（只返回 JSON，不要任何解释）："""

_QUIZ_CHOICE_REQUIREMENTS = """1. 出单选题
2. 固定 4 个选项，options 里必须有一项与 correct_answer 逐字相同
3. options 每一项都是纯内容，不要写 A) / B) / 1. 这类前缀
4. 错误选项必须是「看起来合理但确实错误」的：同一概念的错细节、相邻概念的混淆、常见算错的结果。
   禁止「以上都对 / 以上都不对」，禁止一眼假的凑数项
5. 返回 JSON 格式，必须包含以下字段：
   - question: 题目文本
   - correct_answer: 标准答案（与 options 里某一项逐字相同）
   - options: 4 个选项的字符串列表
   - explanation: 解答过程或为什么这是正确答案
"""

_QUIZ_FILL_REQUIREMENTS = """1. 出填空题
2. options 必须是 null，correct_answer 是一个可逐字比对的短语
3. 返回 JSON 格式，必须包含以下字段：
   - question: 题目文本
   - correct_answer: 标准答案（一个短语）
   - options: null
   - explanation: 解答过程或为什么这是正确答案
"""

_QUIZ_SHORT_ANSWER_REQUIREMENTS = """1. 出简答题：问「为什么 / 怎么算 / 有什么区别」这类要自己组织答案的问题，不要问成填空
2. options 必须是 null
3. correct_answer 写成**要点式参考答案**：3–5 条要点，每条一行，用「1. 」「2. 」编号
4. explanation 里写「评分要点」：命中哪几条算答对、常见错答长什么样
5. 返回 JSON 格式，必须包含以下字段：
   - question: 题目文本
   - correct_answer: 要点式参考答案（多行，每条要点一行）
   - options: null
   - explanation: 评分要点
"""

_QUIZ_REQUIREMENTS = {
    "single_choice": _QUIZ_CHOICE_REQUIREMENTS,
    "fill_blank": _QUIZ_FILL_REQUIREMENTS,
    "short_answer": _QUIZ_SHORT_ANSWER_REQUIREMENTS,
}

_QUIZ_EXAMPLE_CHOICE = """
示例：
{
  "question": "关系数据库中，第一范式（1NF）要求...",
  "correct_answer": "属性值必须是原子的",
  "options": ["属性值必须是原子的", "任何字段都不能为空", "所有字段都是主键", "表必须有外键"],
  "explanation": "1NF 的定义就是要求所有属性值都是原子的..."
}

"""

_QUIZ_EXAMPLE_FILL = """
示例：
{
  "question": "关系数据库中，第一范式（1NF）要求所有属性值都是____。",
  "correct_answer": "原子的",
  "options": null,
  "explanation": "1NF 的定义就是要求所有属性值都是原子的..."
}

"""

_QUIZ_EXAMPLE_SHORT_ANSWER = """
示例：
{
  "question": "LL(1) 文法为什么要求同一非终结符各候选的 FIRST 集不相交？",
  "correct_answer": "1. 预测分析表的每个格子只能填一条产生式\\n2. FIRST 集有交集时，同一个格子会被填进两条候选\\n3. 那样只看下一个输入符号就无法唯一确定用哪条产生式",
  "options": null,
  "explanation": "评分要点：命中「表格格子冲突」与「无法唯一确定候选」两条即算答对；只答「会冲突」而说不出为什么算部分正确。"
}

"""

_QUIZ_EXAMPLES = {
    "single_choice": _QUIZ_EXAMPLE_CHOICE,
    "fill_blank": _QUIZ_EXAMPLE_FILL,
    "short_answer": _QUIZ_EXAMPLE_SHORT_ANSWER,
}

QUIZ_TYPES = ("single_choice", "fill_blank", "short_answer")

_EXTRACTION_PROMPT_TEMPLATE = """你在帮老师根据课件出题。下面是同一门课的课件片段。
{topic_hint}{session_hint}
{excerpts}

请提取这些片段里**明确讲到**的知识点，返回 JSON：
{{"knowledge_points": [
  {{"fragment": 1, "chapter": "语法分析", "point": "LL(1) 判定条件"}}
]}}

约束：
1. point 是一个短语（不超过 15 字），必须是片段里真实出现的概念，不要造新名词
2. 每个片段最多提炼 2 个知识点；片段没有明确概念就跳过它
3. chapter 用文件名或片段里的章节标题，判断不出来就给 "未标注"
4. fragment 是上面 [片段 N] 的编号，只能取 1 到 {fragment_count}，不要自己编
5. 只返回 JSON，不要解释"""

_SECTION_EXTRACTION_PROMPT_TEMPLATE = """你在帮老师根据课件出题。下面是同一门课里几节的片段。
{topic_hint}{session_hint}
{excerpts}

请提取这些片段里**明确讲到**的知识点，返回 JSON：
{{"knowledge_points": [
  {{"fragment": 1, "point": "LL(1) 判定条件"}}
]}}

约束：
1. point 是一个短语（不超过 15 字），必须是片段里真实出现的概念，不要造新名词
2. 每个片段最多提炼 2 个知识点；片段没有明确概念就跳过它
3. fragment 是上面 [片段 N] 的编号，只能取 1 到 {fragment_count}，不要自己编
4. 只返回 JSON，不要解释"""

_QUIZ_LLM_BUDGET_S = 150.0

_QUIZ_STEP_BUDGET_S = 540.0

_EXTRACT_BUDGET_S = 120.0

_SOURCES_BUDGET_S = 300.0

_GENERATION_TEMPERATURE = 0.7

_EXTRACTION_TEMPERATURE = 0.3

_LLM_MAX_TOKENS = 32000

SAMPLED_SEGMENTS = 5

POINTS_PER_EXCERPT = 2

EVIDENCE_PER_POINT = 2

_MAX_AVOID_QUESTIONS = 20

_EXCERPT_CHARS = 1500

_CONTEXT_MESSAGES = 20
_CONTEXT_QUESTIONS = 3
_CONTEXT_PART_CHARS = 120

_CONTEXT_TOOL_NAMES = (
    "exam_point_analyzer",
    "knowledge_explainer",
    "analogy_generator",
    "comparison_generator",
)

_GREETING_MAX_CHARS = 6
_GREETINGS = frozenset(
    {
        "你好", "您好", "在吗", "hi", "hello", "hey",
        "谢谢", "多谢", "感谢", "谢谢老师", "好的", "好", "嗯", "嗯嗯",
        "继续", "行", "可以", "ok", "okay", "明白", "收到", "对", "是的",
    }
)




def _evidence_items(evidence: list[dict] | None) -> list[dict]:
    items: list[dict] = []
    for row in evidence or []:
        items.append(
            {
                "text": row.get("text") or row.get("content") or "",
                "doc_title": row.get("doc_title"),
                "page_number": row.get("page_number"),
                "file_id": row.get("file_id"),
                "chunk_id": row.get("chunk_id"),
            }
        )
    return items


def _trim(text_body: str | None, limit: int = _EXCERPT_CHARS) -> str:
    content = (text_body or "").strip()
    if len(content) <= limit:
        return content
    return content[:limit] + "…"


def _render_evidence_block(items: list[dict]) -> str:
    if not items:
        return ""
    lines = []
    for number, item in enumerate(items, start=1):
        page = item["page_number"]
        title = item["doc_title"] or "资料"
        where = f"{title} 第 {page} 页" if page is not None else title
        lines.append(f"[{number}] {where}：{_trim(item['text'])}")
    return "\n参考片段：\n" + "\n".join(lines) + "\n"


def _render_knowledge_point_block(knowledge_point: dict | None) -> str:
    if not knowledge_point:
        return ""
    chapter = knowledge_point.get("chapter") or "未标注"
    point = knowledge_point.get("point") or ""
    return f"\n本题只考这一个知识点：{chapter} / {point}\n"


def _render_blocked_block(blocked_question: str | None) -> str:
    question = (blocked_question or "").strip()
    if not question:
        return ""
    return (
        "\n上一版生成的题目与这套里已有的题重复了："
        f"{question}。这一道必须换一个考法（换问法、换侧面、换干扰项），"
        "不得与下面任何一道相同。\n"
    )


def _duplicate_question(
    question: str | None, known_questions: list[str] | None
) -> str | None:
    normalized = normalize_question(question)
    if not normalized:
        return None
    for other in known_questions or []:
        if other and normalize_question(other) == normalized:
            return other
    return None


def _render_avoid_block(avoid_questions: list[str] | None) -> str:
    questions = [q for q in (avoid_questions or []) if q][-_MAX_AVOID_QUESTIONS:]
    if not questions:
        return ""
    lines = "\n".join(f"- {question}" for question in questions)
    return f"\n这套题里已经出过的题目（不要重复，换个角度）：\n{lines}\n"


def _render_grounding_requirement(
    items: list[dict], knowledge_point: dict | None, start: int = 4
) -> str:
    lines: list[str] = []
    if knowledge_point:
        lines.append(
            f"{start + len(lines)}. 题目必须直接考「{knowledge_point.get('point')}」这个知识点，不要扩展到别的知识点"
        )
    if items:
        lines.append(
            f"{start + len(lines)}. 题干与答案里不要出现来源编号（不要写 [1] 这类角标），也不要写「根据片段」"
        )
        if not knowledge_point:
            lines.append(
                f"{start + len(lines)}. 题目必须落在上面片段讲到的内容上，不要用课件之外的知识凑题"
            )
    return "\n".join(lines) + "\n" if lines else ""


def _render_quiz_prompt(
    *,
    topic: str | None,
    evidence: list[dict] | None,
    knowledge_point: dict | None = None,
    avoid_questions: list[str] | None = None,
    quiz_type: str = "single_choice",
    blocked_question: str | None = None,
) -> str:
    items = _evidence_items(evidence)
    requirement = _QUIZ_REQUIREMENTS.get(quiz_type, _QUIZ_CHOICE_REQUIREMENTS)
    if knowledge_point:
        chapter = (knowledge_point.get("chapter") or "").strip()
        topic_hint = chapter if chapter and chapter != "未标注" else "课件"
    elif items:
        topic_hint = "课件片段"
    elif topic:
        topic_hint = f"主题：{topic}"
    else:
        topic_hint = _DEFAULT_TOPIC
    return _QUIZ_PROMPT_TEMPLATE.format(
        topic_hint=topic_hint,
        knowledge_point_block=_render_knowledge_point_block(knowledge_point),
        evidence_block=_render_evidence_block(items),
        blocked_block=_render_blocked_block(blocked_question),
        avoid_block=_render_avoid_block(avoid_questions),
        requirement_block=requirement,
        grounding_requirement=_render_grounding_requirement(
            items, knowledge_point, start=requirement.count("\n") + 1
        ),
        example_block="" if knowledge_point else _QUIZ_EXAMPLES.get(quiz_type, ""),
    )


def _excerpt(row: dict) -> str:
    return _trim(row.get("content"))


def _render_extraction_prompt(
    chunks: list[dict],
    *,
    topic: str | None = None,
    session_context: str | None = None,
    mode: str = "material",
) -> str:
    excerpts = []
    for number, chunk in enumerate(chunks, start=1):
        title = chunk.get("doc_title") or "资料"
        page = chunk.get("page_number")
        heading = (chunk.get("heading_path") or "").strip()
        if mode == "section" and heading:
            where = f"《{title}》{heading}"
        else:
            where = (
                f"《{title}》第 {page} 页" if page is not None else f"《{title}》"
            )
        excerpts.append(f"[片段 {number}] {where}\n{_excerpt(chunk)}")

    topic_hint = (
        f"\n这次出题的方向是「{topic}」，优先提炼与它相关的知识点。\n" if topic else ""
    )
    session_hint = (
        f"\n学生最近在学：{session_context}。优先提炼这方面的知识点。\n"
        if session_context
        else ""
    )
    template = _EXTRACTION_PROMPT_TEMPLATE
    if mode == "section":
        template = _SECTION_EXTRACTION_PROMPT_TEMPLATE
    return template.format(
        topic_hint=topic_hint,
        session_hint=session_hint,
        excerpts="\n\n".join(excerpts),
        fragment_count=len(chunks),
    )


def _parse_json_payload(
    content: str,
    *,
    stage: str,
    finish_reason: str | None = None,
    attempt: int = 1,
) -> dict:
    text_body = content or ""
    if finish_reason == "length":
        logger.warning(
            "quiz_generation_truncated",
            stage=stage,
            finish_reason=finish_reason,
            content_len=len(text_body),
            tail=text_body[-20:],
        )

    try:
        return json.loads(text_body)
    except (json.JSONDecodeError, TypeError):
        pass

    match = re.search(r"\{.*\}", text_body, re.DOTALL)
    if match:
        try:
            return json.loads(match.group())
        except json.JSONDecodeError:
            pass

    if not text_body.rstrip().endswith("}"):
        logger.warning(
            "quiz_json_incomplete",
            stage=stage,
            finish_reason=finish_reason,
            content_len=len(text_body),
            tail=text_body[-20:],
        )
    raise ValidationError(
        f"LLM 返回不是有效 JSON（{stage} attempt {attempt}）：{text_body[:100]}"
    )


def _settled_quiz_type(generated: dict, wanted: str) -> str:
    options = generated.get("options")
    if isinstance(options, list) and len(options) >= 2:
        return "single_choice"
    return wanted if wanted in ("fill_blank", "short_answer") else "fill_blank"


def _coerce_quiz_type(generated: dict, wanted: str) -> dict:
    options = generated.get("options")
    as_choice = isinstance(options, list) and len(options) >= 2
    produced = _settled_quiz_type(generated, wanted)
    if produced != wanted:
        logger.info(
            "quiz_type_degraded",
            wanted=wanted,
            produced=produced,
            question_len=len(str(generated.get("question") or "")),
        )
    if not as_choice:
        return {**generated, "options": None}
    return generated


def _options_fit_answer(options: list[str] | None, correct_answer: str) -> bool:
    answer = normalize_answer(correct_answer)
    if not answer:
        return False
    return any(normalize_answer(option) == answer for option in options or [])


def _page_from_raw(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _normalize_points(
    payload: dict,
    chunks: list[dict],
    mode: str = "material",
) -> list[dict]:
    by_fragment = {
        number: chunk for number, chunk in enumerate(chunks, start=1)
    }
    by_file = {str(chunk["file_id"]): chunk for chunk in chunks}

    kept: list[dict] = []
    seen: set[tuple[str, str]] = set()
    per_where: dict[tuple[str, object], int] = {}

    for raw in payload.get("knowledge_points") or []:
        if not isinstance(raw, dict):
            continue
        point = str(raw.get("point") or "").strip()
        if not point:
            continue

        chunk = None
        page = None
        try:
            fragment = int(raw.get("fragment"))
        except (TypeError, ValueError):
            fragment = None
        if fragment is not None:
            chunk = by_fragment.get(fragment)
            if chunk is not None:
                page = chunk.get("page_number")
        else:
            chunk = by_file.get(str(raw.get("file_id") or "").strip())
            if chunk is not None:
                page = _page_from_raw(raw.get("page")) or chunk.get("page_number")
        if chunk is None:
            continue
        file_id = str(chunk["file_id"])
        section_idx = chunk.get("section_idx")
        if mode == "section":
            chapter = (chunk.get("heading_path") or "").strip() or "未标注"
            page = chunk.get("page_number")
            section_idx = section_idx if section_idx is not None else None
        else:
            chapter = str(raw.get("chapter") or "").strip() or "未标注"
            section_idx = None
        point = point[:200]
        chapter = chapter[:200]

        where = _unit_key({"file_id": file_id, "section_idx": section_idx,
                           "page_number": page})
        if per_where.get(where, 0) >= POINTS_PER_EXCERPT:
            continue
        if (file_id, point) in seen:
            continue

        seen.add((file_id, point))
        per_where[where] = per_where.get(where, 0) + 1
        kept.append(
            {
                "file_id": file_id,
                "page": page,
                "chapter": chapter,
                "point": point,
                "section_idx": section_idx,
            }
        )

    return kept


def _support_evidence(point: dict, chunks: list[dict]) -> list[dict]:
    band = _point_band(point)
    same_file = [chunk for chunk in chunks if str(chunk["file_id"]) == str(point.get("file_id"))]
    same_unit = [chunk for chunk in same_file if _unit_key(chunk) == band]
    picked = same_unit or same_file
    return picked[:EVIDENCE_PER_POINT]


def _plan_quiz_sources(
    points: list[dict],
    used: dict[str, int],
    count: int,
    per_point_limit: int = 2,
) -> list[dict]:
    taken = dict(used)
    plan: list[dict] = []

    while len(plan) < count:
        candidates = sorted(
            enumerate(points),
            key=lambda pair: (taken.get(str(pair[1]["id"]), 0), pair[0]),
        )
        progressed = False
        for _position, point in candidates:
            if len(plan) >= count:
                break
            point_id = str(point["id"])
            if taken.get(point_id, 0) >= per_point_limit:
                continue
            plan.append(point)
            taken[point_id] = taken.get(point_id, 0) + 1
            progressed = True
        if not progressed:
            break

    return plan


def _unit_key(unit: dict) -> tuple[str, int | None]:
    if unit.get("section_idx") is not None:
        return (str(unit["file_id"]), int(unit["section_idx"]))
    page = unit.get("page_number")
    if page is None:
        page = unit.get("page")
    return (str(unit["file_id"]), int(page) if page is not None else 0)


def _point_band(point: dict) -> tuple[str, int | None]:
    return _unit_key(point)


def _is_meaningful(text_body: str | None) -> bool:
    cleaned = re.sub(r"[\s，。！？、,.!?~～…]+", "", text_body or "")
    if not cleaned:
        return False
    if cleaned.lower() in _GREETINGS:
        return False
    return len(cleaned) > 2


def _pick_session_context(rows: list[dict]) -> str | None:
    for index, row in enumerate(rows):
        tools = row.get("selected_tools") or []
        if not any(name in tools for name in _CONTEXT_TOOL_NAMES):
            continue
        answer = (row.get("content") or "").strip()
        question = next(
            (
                (other.get("content") or "").strip()
                for other in rows[index + 1 :]
                if other.get("role") == "user" and _is_meaningful(other.get("content"))
            ),
            "",
        )
        parts = [part[:_CONTEXT_PART_CHARS] for part in (question, answer) if part]
        if parts:
            return " / ".join(parts)

    questions = [
        (row.get("content") or "").strip()[:_CONTEXT_PART_CHARS]
        for row in rows
        if row.get("role") == "user" and _is_meaningful(row.get("content"))
    ][:_CONTEXT_QUESTIONS]
    return "；".join(questions) or None


def _quiz_session_id(set_id: str, session_id: str | None) -> str:
    return session_id or f"quiz-{set_id}"


class QuizGenerationService:

    def __init__(self, session_factory=get_session) -> None:
        self._session = session_factory
        from modules.chat.service import ChatRepository
        from modules.files.points import FilePointsService
        from modules.files.service import FileService

        self._quiz_sets = QuizSetRepository()
        self._points = FilePointsService(session_factory=session_factory)
        self._files = FileService(session_factory=session_factory)
        self._messages = ChatRepository(session_factory=session_factory)
        from modules.files.points import STATUS_OK as FILE_POINTS_OK

        self._file_points = FilePointsService(session_factory=session_factory)
        self._file_points_ok = FILE_POINTS_OK

    @staticmethod
    def _parse_uuid(value: str, message: str) -> uuid.UUID:
        """id 不是合法 UUID 时与「不存在」同义，不能让 500 泄露内部格式。"""
        try:
            return uuid.UUID(str(value))
        except (ValueError, AttributeError, TypeError):
            raise NotFoundException(message)

    async def _ask_json(
        self,
        prompt: str,
        *,
        stage: str,
        session_id: str | None,
        temperature: float,
        deadline_at: float,
        budget: int = _LLM_MAX_TOKENS,
    ) -> dict:
        client = get_chat_client()
        for attempt in (1, 2):
            started_at = time.monotonic()
            content, finish_reason = await asyncio.to_thread(
                client.text_with_finish_reason,
                [{"role": "user", "content": prompt}],
                session_id=session_id,
                temperature=temperature,
                max_tokens=budget,
                deadline_at=deadline_at,
                stage=stage,
            )
            logger.info(
                "quiz_llm_call",
                stage=stage,
                attempt=attempt,
                max_tokens=budget,
                finish_reason=finish_reason,
                content_len=len(content or ""),
                duration_ms=round((time.monotonic() - started_at) * 1000, 1),
            )
            try:
                return _parse_json_payload(
                    content, stage=stage, finish_reason=finish_reason
                )
            except ValidationError:
                if attempt == 2:
                    raise
                logger.warning(
                    "quiz_llm_retry",
                    stage=stage,
                    attempt=attempt,
                    max_tokens=budget,
                    finish_reason=finish_reason,
                    content_len=len(content or ""),
                )


    async def validate_file_ids(
        self,
        *,
        notebook_id: str,
        user_id: str,
        file_ids: list[str] | None,
    ) -> list[str] | None:
        async with self._session() as session:
            nid = self._parse_uuid(notebook_id, "笔记本不存在")
            notebook = await session.get(Notebook, nid)
            if notebook is None:
                raise NotFoundException("笔记本不存在")
            if notebook.user_id != user_id:
                raise PermissionException(f"无权访问笔记本 {notebook_id}")

            allowed = await self._files.quiz_source_file_ids(
                session,
                notebook_id=nid,
                user_id=user_id,
                category=FILE_CATEGORY_MATERIAL,
                need_embedding=True,
            )

        wanted = list(dict.fromkeys(str(file_id) for file_id in (file_ids or [])))

        if not wanted:
            if not allowed:
                raise BadRequestError("这个笔记本没有可出题的课件")
            return allowed

        allowed_set = set(allowed)
        invalid = [file_id for file_id in wanted if file_id not in allowed_set]
        if invalid:
            raise BadRequestError(
                f"有 {len(invalid)} 份资料不能用来出题"
                "（未启用、没有向量，或试卷不能作为出题来源）"
            )

        return wanted


    async def sample_chunks(
        self,
        *,
        notebook_id: str,
        user_id: str,
        file_ids: list[str],
        segments: int = SAMPLED_SEGMENTS,
    ) -> list[dict]:
        async with self._session() as session:
            return await self._files.sampled_chunks(
                session,
                notebook_id=uuid.UUID(str(notebook_id)),
                user_id=user_id,
                file_ids=list(file_ids),
                segments=segments,
            )


    async def prepare_quiz_sources(
        self,
        *,
        set_id: str,
        notebook_id: str,
        user_id: str,
        file_ids: list[str],
        count: int,
        topic: str | None = None,
        deadline_at: float | None = None,
    ) -> dict:
        budget = (
            deadline_at if deadline_at is not None else time.monotonic() + _SOURCES_BUDGET_S
        )
        await self._seed_file_points(
            set_id=set_id,
            notebook_id=notebook_id,
            file_ids=file_ids,
            deadline_at=budget,
        )

        candidates = await self._point_candidates(
            set_id=set_id,
            notebook_id=notebook_id,
            user_id=user_id,
            file_ids=file_ids,
        )
        if not candidates:
            logger.warning(
                "quiz_points_unavailable", set_id=str(set_id), files=len(file_ids)
            )
            return await self._prepare_degraded(
                set_id=set_id,
                notebook_id=notebook_id,
                user_id=user_id,
                file_ids=file_ids,
                count=count,
                topic=topic,
            )

        point_counts, file_counts, section_counts = await self._set_usage(set_id)
        for candidate in candidates:
            candidate["point_cnt"] = point_counts.get(candidate["point_id"], 0)
            candidate["file_cnt"] = file_counts.get(candidate["file_id"], 0)
            candidate["sec_cnt"] = section_counts.get(
                point_selection.section_key(candidate), 0
            )

        picked = point_selection.select_points(
            candidates,
            count,
            seed=point_selection.selection_seed(
                user_id=user_id, notebook_id=notebook_id, set_no=str(set_id)
            ),
            topic=topic,
        )
        rows = await self._ensure_set_rows(set_id, picked)
        evidence = await self._point_evidence(
            point_ids=[point["point_id"] for point in picked],
            file_ids=file_ids,
            notebook_id=notebook_id,
        )

        logger.info(
            "quiz_points_planned",
            set_id=str(set_id),
            requested=count,
            candidates=len(candidates),
            points=[point["point_id"] for point in picked],
        )
        return {
            "sources": [
                {
                    "knowledge_point": rows.get(point["point_id"]),
                    "evidence": evidence.get(point["point_id"], []),
                }
                for point in picked
            ],
            "note": None,
        }

    async def _point_candidates(
        self, *, set_id: str, notebook_id: str, user_id: str, file_ids: list[str]
    ) -> list[dict]:
        if not file_ids:
            return []
        async with self._session() as session:
            return await self._points.point_candidates(
                session,
                set_id=uuid.UUID(str(set_id)),
                notebook_id=uuid.UUID(str(notebook_id)),
                user_id=user_id,
                file_ids=list(file_ids),
                weakness_window=point_selection.WEAKNESS_WINDOW,
            )

    async def _set_usage(
        self, set_id: str
    ) -> tuple[dict[str, int], dict[str, int], dict[tuple[str, int | None], int]]:
        try:
            sid = uuid.UUID(str(set_id))
        except (ValueError, AttributeError, TypeError):
            return {}, {}, {}
        async with self._session() as session:
            rows = await self._quiz_sets.set_usage(session, sid)

        points: dict[str, int] = {}
        files: dict[str, int] = {}
        sections: dict[tuple[str, int | None], int] = {}
        for row in rows:
            used = int(row["used"])
            if row["point_id"]:
                points[row["point_id"]] = points.get(row["point_id"], 0) + used
            files[row["file_id"]] = files.get(row["file_id"], 0) + used
            key = _unit_key(
                {
                    "file_id": row["file_id"],
                    "section_idx": row["section_idx"],
                    "page_number": row["page"],
                }
            )
            sections[key] = sections.get(key, 0) + used
        return points, files, sections

    async def _ensure_set_rows(
        self, set_id: str, picked: list[dict]
    ) -> dict[str, dict]:
        existing = await self._load_points(set_id)
        by_pair: dict[tuple[str, str], dict] = {}
        by_point: dict[str, dict] = {}
        for row in existing:
            if not row["point_id"]:
                continue
            by_pair.setdefault((row["point_id"], row["file_id"]), row)
            by_point.setdefault(row["point_id"], row)

        rows: dict[str, dict] = {}
        missing: list[dict] = []
        for point in picked:
            point_id = str(point["point_id"])
            if point_id in rows:
                continue
            row = by_pair.get((point_id, str(point["file_id"]))) or by_point.get(point_id)
            if row is None:
                row = {
                    "file_id": str(point["file_id"]),
                    "page": point.get("page"),
                    "chapter": (point.get("heading_path") or "").strip() or "未标注",
                    "point": point.get("name") or "",
                    "section_idx": point.get("section_idx"),
                    "point_id": point_id,
                }
                missing.append(row)
            rows[point_id] = row

        if missing:
            for saved in await self._save_points(set_id, missing):
                rows[str(saved["point_id"])] = saved
            logger.info(
                "quiz_points_backfilled", set_id=str(set_id), count=len(missing)
            )
        return rows

    async def _point_evidence(
        self,
        *,
        point_ids: list[str],
        file_ids: list[str],
        notebook_id: str,
        limit: int = EVIDENCE_PER_POINT,
    ) -> dict[str, list[dict]]:
        if not point_ids or not file_ids:
            return {}
        async with self._session() as session:
            rows = await self._points.point_evidence(
                session,
                point_ids=list(point_ids),
                file_ids=list(file_ids),
                notebook_id=uuid.UUID(str(notebook_id)),
            )

        evidence: dict[str, list[dict]] = {}
        for row in rows:
            bucket = evidence.setdefault(row["point_id"], [])
            if len(bucket) < limit:
                bucket.append(dict(row))
        return evidence

    async def _seed_file_points(
        self,
        *,
        set_id: str,
        notebook_id: str,
        file_ids: list[str],
        deadline_at: float,
    ) -> None:
        if not file_ids:
            return

        results = await asyncio.gather(
            *[
                self._file_points.ensure_file_points(
                    str(file_id), str(notebook_id), deadline_at=deadline_at
                )
                for file_id in file_ids
            ],
            return_exceptions=True,
        )

        existing = await self._load_points(set_id)
        have = {
            (str(point["file_id"]), point["section_idx"], point["point"])
            for point in existing
        }

        collected: list[dict] = []
        for file_id, result in zip(file_ids, results):
            if isinstance(result, BaseException):
                logger.error(
                    "file_points_failed",
                    set_id=str(set_id),
                    file_id=str(file_id),
                    error=str(result),
                )
                logger.info(
                    "file_points_unavailable", set_id=str(set_id), file_id=str(file_id)
                )
                continue
            status, _point_ids = result
            if status != self._file_points_ok:
                logger.info(
                    "file_points_unavailable",
                    set_id=str(set_id),
                    file_id=str(file_id),
                    status=status,
                )
                continue
            for point in await self._file_points.contributions(
                notebook_id=str(notebook_id), file_id=str(file_id)
            ):
                key = (
                    str(point["file_id"]),
                    point["section_idx"],
                    point["point"],
                )
                if key in have:
                    continue
                have.add(key)
                collected.append(point)

        if not collected:
            return

        await self._save_points(set_id, collected)
        logger.info(
            "file_points_copied",
            set_id=str(set_id),
            files=len({point["file_id"] for point in collected}),
            points=len(collected),
        )

    async def _prepare_degraded(
        self,
        *,
        set_id: str,
        notebook_id: str,
        user_id: str,
        file_ids: list[str],
        count: int,
        topic: str | None,
        mode: str = "material",
    ) -> dict:
        chunks = await self.sample_chunks(
            notebook_id=notebook_id, user_id=user_id, file_ids=file_ids
        )
        if not chunks:
            raise ValidationError("勾选的资料里没有可用的片段（可能还没向量化）")

        points = await self._load_points(set_id)
        note: str | None = None
        if not points:
            context = await self.session_context(notebook_id)
            try:
                extracted = await self._extract_knowledge_points(
                    chunks=chunks,
                    session_id=f"quiz-{set_id}",
                    topic=topic,
                    session_context=context,
                    deadline_at=time.monotonic() + _EXTRACT_BUDGET_S,
                    mode=mode,
                )
            except (ValidationError, UpstreamError, DeadlineExceeded) as exc:
                logger.error(
                    "quiz_knowledge_points_failed",
                    set_id=str(set_id),
                    error=str(exc),
                )
                extracted = []
            if extracted:
                points = await self._save_points(set_id, extracted)
            else:
                note = "知识点提炼失败，已降级"
                logger.warning(
                    "quiz_knowledge_points_degraded",
                    set_id=str(set_id),
                    chunks=len(chunks),
                )
                return {
                    "sources": [
                        {
                            "knowledge_point": None,
                            "evidence": [chunks[index % len(chunks)]],
                        }
                        for index in range(count)
                    ],
                    "note": note,
                }

        used = await self._point_usage(set_id)
        plan = _plan_quiz_sources(points, used, count)
        if len(plan) < count:
            logger.warning(
                "quiz_sources_shortfall",
                set_id=str(set_id),
                points=len(points),
                planned=len(plan),
                requested=count,
            )
        return {
            "sources": [
                {"knowledge_point": point, "evidence": _support_evidence(point, chunks)}
                for point in plan
            ],
            "note": None,
        }

    async def session_context(self, notebook_id: str) -> str | None:
        async with self._session() as session:
            rows = await self._messages.recent_turns(
                session,
                notebook_id=uuid.UUID(str(notebook_id)),
                status="ok",
                limit=_CONTEXT_MESSAGES,
            )
        return _pick_session_context(rows)

    async def _extract_knowledge_points(
        self,
        *,
        chunks: list[dict],
        session_id: str | None,
        topic: str | None,
        session_context: str | None,
        deadline_at: float,
        mode: str = "material",
    ) -> list[dict]:
        prompt = _render_extraction_prompt(
            chunks, topic=topic, session_context=session_context, mode=mode
        )
        payload = await self._ask_json(
            prompt,
            stage="knowledge_points",
            session_id=session_id,
            temperature=_EXTRACTION_TEMPERATURE,
            deadline_at=deadline_at,
        )
        if not isinstance(payload, dict):
            payload = {"knowledge_points": payload}
        points = _normalize_points(payload, chunks, mode=mode)
        raw = payload.get("knowledge_points")
        logger.info(
            "quiz_knowledge_points_extracted",
            chunks=len(chunks),
            returned=len(raw) if isinstance(raw, list) else None,
            points=len(points),
        )
        return points

    async def _load_points(self, set_id: str) -> list[dict]:
        try:
            sid = uuid.UUID(str(set_id))
        except (ValueError, AttributeError, TypeError):
            return []
        async with self._session() as session:
            rows = await self._quiz_sets.knowledge_points(session, set_id=sid)
        return [
            {
                "id": str(row["id"]),
                "file_id": str(row["file_id"]),
                "page": row["page"],
                "chapter": row["chapter"],
                "point": row["point"],
                "section_idx": row["section_idx"],
                "point_id": str(row["point_id"]) if row["point_id"] else None,
            }
            for row in rows
        ]

    async def _save_points(self, set_id: str, points: list[dict]) -> list[dict]:
        sid = uuid.UUID(str(set_id))
        now = datetime.now(timezone.utc)
        saved: list[dict] = []
        async with self._session() as session:
            for position, point in enumerate(points):
                row_id = uuid.uuid4()
                linked = point.get("point_id")
                session.add(
                    QuizSetKnowledgePoint(
                        id=row_id,
                        set_id=sid,
                        file_id=uuid.UUID(str(point["file_id"])),
                        page=point["page"],
                        chapter=point["chapter"],
                        point=point["point"],
                        section_idx=point.get("section_idx"),
                        point_id=uuid.UUID(str(linked)) if linked else None,
                        created_at=now + timedelta(microseconds=position),
                    )
                )
                saved.append({**point, "id": str(row_id)})
            await session.commit()
        logger.info("quiz_knowledge_points_saved", set_id=str(set_id), count=len(saved))
        return saved

    async def _point_usage(self, set_id: str) -> dict[str, int]:
        try:
            sid = uuid.UUID(str(set_id))
        except (ValueError, AttributeError, TypeError):
            return {}
        async with self._session() as session:
            rows = await self._quiz_sets.point_usage(session, sid)
        return {row["point_id"]: int(row["total"]) for row in rows}


    async def generate_quiz_with_verification(
        self,
        set_id: str,
        topic: str | None = None,
        evidence: list[dict] | None = None,
        session_id: str | None = None,
        max_retries: int = 3,
        knowledge_point: dict | None = None,
        avoid_questions: list[str] | None = None,
        quiz_type: str = "single_choice",
        blocked_question: str | None = None,
        duplicate_retries: int = 1,
        *,
        slot: int,
        lease_token: int,
    ) -> dict | None:
        quiz_set_id = self._parse_uuid(set_id, "试题集不存在")

        async with self._session() as session:
            exists = await session.get(QuizSet, quiz_set_id) is not None
        if not exists:
            raise NotFoundException("试题集不存在")

        session_id = _quiz_session_id(set_id, session_id)
        step_deadline_at = time.monotonic() + _QUIZ_STEP_BUDGET_S

        for attempt in range(max_retries):
            try:
                generated = await self._generate_quiz_by_llm(
                    topic=topic,
                    evidence=evidence,
                    session_id=session_id,
                    knowledge_point=knowledge_point,
                    avoid_questions=avoid_questions,
                    quiz_type=quiz_type,
                    blocked_question=blocked_question,
                    step_deadline_at=step_deadline_at,
                )
                generated = _coerce_quiz_type(generated, quiz_type)
                if generated.get("options") and not _options_fit_answer(
                    generated["options"], generated.get("correct_answer", "")
                ):
                    logger.warning(
                        "quiz_options_mismatch",
                        slot=slot,
                        options=len(generated["options"]),
                    )
                    generated = {**generated, "options": None}
                if _duplicate_question(
                    generated.get("question"), avoid_questions
                ) is not None:
                    raise DuplicateQuizError(
                        "这道题与这套里已有的题重复了",
                        question=str(generated.get("question") or ""),
                    )
                logger.info(
                    "quiz_generated",
                    attempt=attempt + 1,
                    question_len=len(generated.get("question", "")),
                )

                quiz = await self._save_quiz(
                    set_id=quiz_set_id,
                    slot=slot,
                    lease_token=lease_token,
                    question=generated["question"],
                    correct_answer=generated.get("correct_answer", ""),
                    options=generated.get("options"),
                    quiz_type=_settled_quiz_type(generated, quiz_type),
                    explanation=generated.get("explanation"),
                    evidence=evidence,
                    knowledge_point=knowledge_point,
                )
                if quiz is None:
                    logger.info(
                        "quiz_slot_skipped",
                        set_id=str(quiz_set_id),
                        slot=slot,
                    )
                    return None
                logger.info(
                    "quiz_persisted",
                    quiz_id=quiz["id"],
                    set_id=str(quiz_set_id),
                    slot=quiz["slot"],
                    knowledge_point_id=quiz.get("knowledge_point_id"),
                )

                return quiz

            except DuplicateQuizError as exc:
                if duplicate_retries > 0:
                    duplicate_retries -= 1
                    blocked_question = exc.question
                    logger.warning(
                        "quiz_duplicate_requestion",
                        set_id=str(quiz_set_id),
                        slot=slot,
                        question_len=len(blocked_question or ""),
                    )
                    continue
                raise DuplicateQuizError(
                    "与这套里已有的题目重复，重问一次仍未通过",
                    question=exc.question,
                    existing_id=exc.existing_id,
                ) from exc
            except (NotFoundException, LeaseLost):
                raise
            except Exception as e:
                logger.error(
                    "quiz_generation_error",
                    error=str(e),
                    attempt=attempt + 1,
                )
                if attempt == max_retries - 1:
                    raise ValidationError(
                        f"生成题目失败：{str(e)}（已重试 {max_retries} 次）"
                    )
                continue

    async def _generate_quiz_by_llm(
        self,
        topic: str | None = None,
        evidence: list[dict] | None = None,
        session_id: str | None = None,
        knowledge_point: dict | None = None,
        avoid_questions: list[str] | None = None,
        quiz_type: str = "single_choice",
        blocked_question: str | None = None,
        step_deadline_at: float | None = None,
    ) -> dict:
        prompt = _render_quiz_prompt(
            topic=topic,
            evidence=evidence,
            knowledge_point=knowledge_point,
            avoid_questions=avoid_questions,
            quiz_type=quiz_type,
            blocked_question=blocked_question,
        )

        now = time.monotonic()
        deadline_at = (
            min(step_deadline_at, now + _QUIZ_LLM_BUDGET_S)
            if step_deadline_at is not None
            else now + _QUIZ_LLM_BUDGET_S
        )
        return await self._ask_json(
            prompt,
            stage="quiz",
            session_id=session_id,
            temperature=_GENERATION_TEMPERATURE,
            deadline_at=deadline_at,
        )

    async def _save_quiz(
        self,
        *,
        set_id: uuid.UUID,
        slot: int,
        lease_token: int,
        question: str,
        correct_answer: str,
        options: list[str] | None,
        quiz_type: str,
        explanation: str | None = None,
        evidence: list[dict] | None = None,
        knowledge_point: dict | None = None,
    ) -> dict | None:
        if not isinstance(slot, int) or isinstance(slot, bool) or slot < 0:
            raise ValueError(f"slot 必须是非负整数：{slot!r}")
        if not isinstance(lease_token, int) or isinstance(lease_token, bool):
            raise ValueError(f"lease_token 必须是整数：{lease_token!r}")

        quiz_id = uuid.uuid4()
        now = datetime.now(timezone.utc)

        items = _evidence_items(evidence)
        source_ids = [
            str(item["chunk_id"] or item["file_id"]) if (item["chunk_id"] or item["file_id"]) else None
            for item in items
        ] or None
        source_pages = [item["page_number"] for item in items] or None

        point_file_id = (knowledge_point or {}).get("file_id")
        first_file_id = next((item["file_id"] for item in items if item["file_id"]), None)
        source_file_id = point_file_id or first_file_id

        point_id = (knowledge_point or {}).get("id")

        quiz = Quiz(
            id=quiz_id,
            set_id=set_id,
            slot=slot,
            question=question,
            correct_answer=correct_answer,
            quiz_type=quiz_type,
            options=options,
            explanation=explanation,
            created_at=now,
            updated_at=now,
            source_chunk_ids=source_ids,
            source_pages=source_pages,
            source_file_id=_optional_uuid(source_file_id),
            knowledge_point_id=_optional_uuid(point_id),
        )

        async with self._session() as session:
            existing = (
                (
                    await session.execute(
                        select(Quiz).where(
                            Quiz.set_id == set_id, Quiz.question == question
                        )
                    )
                )
                .scalars()
                .first()
            )
            if existing is not None:
                logger.info(
                    "quiz_duplicate_detected",
                    set_id=str(set_id),
                    quiz_id=str(existing.id),
                )
                raise DuplicateQuizError(
                    "这道题与这套里已有的题重复了（原文相等）",
                    question=question,
                    existing_id=str(existing.id),
                )

            written = await self._quiz_sets.insert_slot(
                session,
                quiz_id=quiz_id,
                set_id=set_id,
                slot=slot,
                lease_token=lease_token,
                question=question,
                correct_answer=correct_answer,
                options=options,
                quiz_type=quiz_type,
                explanation=explanation,
                created_at=now,
                updated_at=now,
                source_chunk_ids=source_ids,
                source_pages=source_pages,
                source_file_id=quiz.source_file_id,
                knowledge_point_id=quiz.knowledge_point_id,
            )
            await session.commit()

        if written is not None:
            return _quiz_row(quiz)

        state = await self._settle_rejected_insert(
            set_id=set_id, slot=slot, lease_token=lease_token
        )
        if state == "slot_taken":
            return None
        raise LeaseLost(f"租约已失效：{set_id}（令牌 {lease_token}）")

    async def _settle_rejected_insert(
        self, *, set_id: uuid.UUID, slot: int, lease_token: int
    ) -> str:
        async with self._session() as session:
            row = await self._quiz_sets.insert_state(
                session, set_id=set_id, slot=slot
            )
            await session.commit()

        if row is None:
            raise NotFoundException("试题集不存在")
        if (
            not row["lease_alive"]
            or row["status"] != "running"
            or int(row["lease_token"]) != int(lease_token)
        ):
            raise LeaseLost(f"租约已失效：{set_id}（令牌 {lease_token}）")
        if row["slot_taken"]:
            logger.warning(
                "quiz_slot_already_filled",
                set_id=str(set_id),
                slot=int(slot),
            )
            return "slot_taken"
        logger.error(
            "quiz_save_unexplained",
            set_id=str(set_id),
            slot=int(slot),
            lease_token=int(lease_token),
        )
        raise LeaseLost(f"插入被挡且原因不明：{set_id}（令牌 {lease_token}）")


def _quiz_row(quiz: Quiz) -> dict:
    return {
        "id": str(quiz.id),
        "set_id": str(quiz.set_id),
        "slot": quiz.slot,
        "question": quiz.question,
        "correct_answer": quiz.correct_answer,
        "quiz_type": quiz.quiz_type,
        "options": quiz.options,
        "explanation": quiz.explanation,
        "knowledge_point_id": (
            str(quiz.knowledge_point_id) if quiz.knowledge_point_id else None
        ),
    }


def _optional_uuid(value: object) -> uuid.UUID | None:
    if value in (None, ""):
        return None
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


quiz_generation_service = QuizGenerationService()
