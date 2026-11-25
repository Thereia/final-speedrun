"""题目生成服务：LLM 生成题目 + GLM-4 二次校验 + 重试逻辑。

关键设计：
1. LLM 生成题目（带难度约束）；prompt 是模块级模板，改文案只动文件开头
2. 出题可以按材料出题：evidence 给片段，不给就凭常识（行为与改造前一致）
3. GLM-4 二次校验难度是否符合要求
4. 重试逻辑：最多 3 次
5. 失败不落库半成品，返回 500 + 明确错误日志
6. 两个模型端点都走 config 的工厂，不在这里拼第二套 HTTP 通道
7. 每道题落进 `quizzes`，`set_id` 必填：一次出题 = 一张套卡，套卡的状态与计数
   归 services/quiz_set_service.py，本文件只管「生成一道题并写进套卡」
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Literal

import structlog
from sqlalchemy import select

from config import create_zhipu_client, get_chat_client
from exceptions import NotFoundException, ValidationError
from storage.database import get_session
from storage.models import Quiz, QuizSet

logger = structlog.get_logger()

# 一次出题最多请求多少道题：每道题都要 LLM 生成 + 校验，放开上限等于让一个
# 请求占住 worker 很久；50 是「一个章节」的量级，够用又不至于失控。
# 上限判定在 services/quiz_set_service.py 的 create()（接口的 400 口径在那里），
# 这里留着这个常量只为兼容旧调用方的引用。
JOB_MAX_COUNT = 50

# ----------------------------------------------------------------------
# 出题 prompt 的词汇表与模板
#
# 改文案、换材料来源、换模型端点，都只动本文件开头这一块，不碰下面的流程代码。
# evidence_block / evidence_requirement 为空串时渲染结果与改造前逐字一致。
# ----------------------------------------------------------------------

_DIFFICULTY_DESCRIPTIONS = {
    "easy": "简单（单个概念或简单操作，2-5 分钟）",
    "medium": "中等（需要多步推理或组合概念，5-10 分钟）",
    "hard": "困难（需要深入理解或综合应用，10+ 分钟）",
}

# 没给主题时的兜底值。它是 prompt 的一部分（模型据此选题材），不是空串。
_DEFAULT_TOPIC = "数据库系统"

_QUIZ_PROMPT_TEMPLATE = """生成一道 {difficulty_desc} 的 {topic_hint} 题目。
{evidence_block}
要求：
1. 题目是选择题或填空题
2. 返回 JSON 格式，必须包含以下字段：
   - question: 题目文本
   - correct_answer: 标准答案
   - options: 选项列表（如果是选择题）或 null（如果是填空题）
   - explanation: 解答过程或为什么这是正确答案
{evidence_requirement}
示例：
{{
  "question": "关系数据库中，第一范式（1NF）要求...",
  "correct_answer": "属性值必须是原子的，不能再分割",
  "options": ["A) 属性值必须是原子的", "B) 任何字段都不能为空", "C) 所有字段都是主键", "D) 表必须有外键"],
  "explanation": "1NF 的定义就是要求所有属性值都是原子的..."
}}

现在生成题目（返回纯 JSON，无额外文字）："""

# 有材料时才追加的要求：答案要说得清依据哪一段（片段在 prompt 里是 [1] [2] ...，
# 答案里写同一个编号即可对上）
_EVIDENCE_REQUIREMENT = (
    "3. 题目必须基于以上片段，correct_answer 要给出来源编号（如 [1]）"
)

# 难度校验用哪个模型：这是端点上的模型名，换校验模型只改这里
_GLM_VERIFY_MODEL = "glm-4"

# 沿用改造前的 0.7 / 1000：解耦不改出题行为，换端点时这两个数仍由调用处显式给出
_GENERATION_TEMPERATURE = 0.7
_GENERATION_MAX_TOKENS = 1000


def _evidence_items(evidence: list[dict] | None) -> list[dict]:
    """把检索结果规整成出题这一层认的形状（唯一一处做字段归一）。

    契约是 ingestion.search() 的行：text / doc_title / page_number / file_id。
    真实检索行里正文列叫 content，所以两个键都接；其余字段按原样取，缺就是 None。
    """
    items: list[dict] = []
    for row in evidence or []:
        items.append(
            {
                "text": row.get("text") or row.get("content") or "",
                "doc_title": row.get("doc_title"),
                "page_number": row.get("page_number"),
                "file_id": row.get("file_id"),
            }
        )
    return items


def _render_evidence_block(items: list[dict]) -> str:
    """片段列表 → prompt 里的一段编号材料；没有材料时返回空串（prompt 不加料）。"""
    if not items:
        return ""
    lines = []
    for number, item in enumerate(items, start=1):
        page = item["page_number"]
        title = item["doc_title"] or "资料"
        where = f"{title} 第 {page} 页" if page is not None else title
        lines.append(f"[{number}] {where}：{item['text']}")
    return "\n参考片段：\n" + "\n".join(lines) + "\n"


def _render_quiz_prompt(
    *,
    difficulty: Literal["easy", "medium", "hard"],
    topic: str | None,
    evidence: list[dict] | None,
) -> str:
    """渲染出题 prompt。纯函数：同样的入参永远得到同一段文字。"""
    items = _evidence_items(evidence)
    return _QUIZ_PROMPT_TEMPLATE.format(
        difficulty_desc=_DIFFICULTY_DESCRIPTIONS[difficulty],
        topic_hint=f"主题：{topic}" if topic else _DEFAULT_TOPIC,
        evidence_block=_render_evidence_block(items),
        evidence_requirement=f"{_EVIDENCE_REQUIREMENT}\n" if items else "",
    )


def _quiz_session_id(
    set_id: str, difficulty: str, session_id: str | None
) -> str:
    """出题在网关侧的「会话」标识。

    有些 OpenAI 兼容网关（如 opencode zen）按对话要求会话级请求头，缺了直接
    400。标识必须**可复现**：同一批题要落在同一个会话里，网关才可能复用
    上下文/缓存；用随机 uuid 等于每道题开一个新会话，白丢这份复用。

    worker 会传 `quiz-{set_id}`（一张套卡 = 一个会话）；没有套卡上下文时
    退回「套卡 id + 难度」，仍是稳定串。
    """
    return session_id or f"quiz-{set_id}-{difficulty}"


class QuizGenerationService:
    """题目生成与验证的用例编排。"""

    def __init__(self, session_factory=get_session) -> None:
        self._session = session_factory

    async def generate_quiz_with_verification(
        self,
        set_id: str,
        difficulty: Literal["easy", "medium", "hard"],
        topic: str | None = None,
        evidence: list[dict] | None = None,
        session_id: str | None = None,
        max_retries: int = 3,
    ) -> dict:
        """生成一道题目挂到套卡上，经过 GLM-4 验证，失败重试。

        流程：
        1. LLM 生成题目（带难度约束）
        2. GLM-4 验证难度是否符合
        3. 若符合，存进 quizzes；否则重试（最多 3 次）
        4. 3 次都失败或任何步骤 LLM 调用失败，抛异常（由 worker 捕获并记成失败题）

        Args:
            set_id: 题目归属的套卡。套卡必须在库里（worker 抢到 running 才会有）
            difficulty: 目标难度（easy / medium / hard），来自套卡
            topic: 题目主题（可选，用于 LLM 生成提示）
            evidence: 出题依据的材料片段（形状见 _evidence_items）。给了就按材料
                出题并把出处记进 source_chunk_ids / source_pages；None 表示凭常识
                出题，与改造前行为一致
            session_id: 提供给网关的会话标识；None 时按套卡 + 难度推导一个稳定串
                （见 _quiz_session_id）。端点不需要该头时 ChatClient 会忽略它
            max_retries: 最多重试次数，默认 3

        Returns:
            {
                "id": str,
                "set_id": str,
                "question": str,
                "correct_answer": str,
                "difficulty": str,
                "options": list or None
            }

        Raises:
            NotFoundException: 套卡不存在
            ValidationError: 生成失败或验证失败
        """
        quiz_set_id = self._parse_uuid(set_id, "试题集不存在")

        async with self._session() as session:
            if await session.get(QuizSet, quiz_set_id) is None:
                raise NotFoundException("试题集不存在")

            # 重试期间沿用同一个会话标识：换标识等于换会话，网关侧复用会断
            session_id = _quiz_session_id(set_id, difficulty, session_id)

            for attempt in range(max_retries):
                try:
                    # 1. LLM 生成题目
                    generated = await self._generate_quiz_by_llm(
                        difficulty=difficulty,
                        topic=topic,
                        evidence=evidence,
                        session_id=session_id,
                        attempt=attempt + 1,
                    )
                    logger.info(
                        "quiz_generated",
                        difficulty=difficulty,
                        attempt=attempt + 1,
                        question_len=len(generated.get("question", "")),
                    )

                    # 2. GLM-4 验证难度
                    verified = await self._verify_difficulty_by_glm(
                        difficulty=difficulty,
                        question=generated["question"],
                        attempt=attempt + 1,
                    )
                    logger.info(
                        "quiz_verified",
                        difficulty=difficulty,
                        verified_difficulty=verified,
                        attempt=attempt + 1,
                    )

                    # 检查验证结果
                    if verified != difficulty:
                        logger.warning(
                            "quiz_verification_mismatch",
                            expected=difficulty,
                            got=verified,
                            attempt=attempt + 1,
                        )
                        continue  # 重试

                    # 3. 验证通过，存库
                    quiz = await self._save_quiz(
                        set_id=quiz_set_id,
                        difficulty=difficulty,
                        question=generated["question"],
                        correct_answer=generated.get("correct_answer", ""),
                        options=generated.get("options"),
                        session=session,
                        evidence=evidence,
                    )
                    logger.info(
                        "quiz_persisted",
                        quiz_id=quiz["id"],
                        set_id=str(quiz_set_id),
                        difficulty=difficulty,
                    )

                    return quiz

                except Exception as e:
                    logger.error(
                        "quiz_generation_error",
                        error=str(e),
                        difficulty=difficulty,
                        attempt=attempt + 1,
                    )
                    if attempt == max_retries - 1:
                        # 最后一次重试也失败，抛异常
                        raise ValidationError(
                            f"生成题目失败：{str(e)}（已重试 {max_retries} 次）"
                        )
                    continue

            # 不应该到这里，但以防万一
            raise ValidationError(
                f"生成题目失败：{max_retries} 次重试后仍未通过验证"
            )

    @staticmethod
    def _parse_uuid(value: str, message: str) -> uuid.UUID:
        """id 不是合法 UUID 时与「不存在」同义，不能让 500 泄露内部格式。"""
        try:
            return uuid.UUID(str(value))
        except (ValueError, AttributeError, TypeError):
            raise NotFoundException(message)

    async def _generate_quiz_by_llm(
        self,
        difficulty: Literal["easy", "medium", "hard"],
        topic: str | None = None,
        evidence: list[dict] | None = None,
        session_id: str | None = None,
        attempt: int = 1,
    ) -> dict:
        """调用 LLM 生成题目。

        evidence 见 _evidence_items：给了就按材料出题，不给就凭常识出题。
        session_id 见 _quiz_session_id：端点要会话头时靠它路由，None 则不带。

        Returns:
            {
                "question": str,
                "correct_answer": str,
                "options": list[str] or None,
                "explanation": str or None
            }
        """
        prompt = _render_quiz_prompt(
            difficulty=difficulty, topic=topic, evidence=evidence
        )

        # 端点 / 模型 / 私有请求头全部来自配置，与问答链路共用同一个客户端：
        # 换模型只改 Settings，不在出题这里维护第二套地址与密钥。
        client = get_chat_client()
        content = await asyncio.to_thread(
            client.text,
            [{"role": "user", "content": prompt}],
            session_id=session_id,
            temperature=_GENERATION_TEMPERATURE,
            max_tokens=_GENERATION_MAX_TOKENS,
        )

        # 模型常把 JSON 包在解释文字或 ```json 里：先直连解析，失败再从文本里
        # 捞第一个对象，两条都失败才算「不是 JSON」。
        try:
            return json.loads(content)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", content, re.DOTALL)
            if match:
                try:
                    return json.loads(match.group())
                except json.JSONDecodeError:
                    pass
            raise ValidationError(
                f"LLM 返回不是有效 JSON（attempt {attempt}）：{content[:100]}"
            )

    async def _verify_difficulty_by_glm(
        self,
        difficulty: Literal["easy", "medium", "hard"],
        question: str,
        attempt: int = 1,
    ) -> str:
        """调用 GLM-4 验证题目难度。

        Returns:
            "easy" / "medium" / "hard"（实际评估的难度）
        """
        prompt = f"""评估以下题目的难度：

{question}

难度定义：
- easy: 单个概念或简单操作，2-5 分钟可完成
- medium: 需要多步推理或组合概念，5-10 分钟
- hard: 需要深入理解或综合应用，10+ 分钟

请返回纯文本，仅一个单词：easy / medium / hard"""

        # 走 config 的智谱客户端：它带 trust_env=False，绕开 Windows 系统代理
        # 那个 [::1] 解析坑（见 create_zhipu_client）；自己拼 httpx 会再踩一次。
        client = create_zhipu_client()
        response = await asyncio.to_thread(
            client.chat.completions.create,
            model=_GLM_VERIFY_MODEL,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.3,
            max_tokens=50,
        )
        content = response.choices[0].message.content.strip().lower()

        if "hard" in content:
            return "hard"
        elif "medium" in content or "中等" in content:
            return "medium"
        elif "easy" in content:
            return "easy"
        else:
            raise ValidationError(
                f"GLM-4 返回无法识别的难度（attempt {attempt}）：{content}"
            )

    async def _save_quiz(
        self,
        set_id: uuid.UUID,
        difficulty: str,
        question: str,
        correct_answer: str,
        options: list[str] | None,
        session,
        evidence: list[dict] | None = None,
    ) -> dict:
        """把这一道题写进套卡，并记下它引用了哪些材料片段。

        source_chunk_ids 与 source_pages 都按 evidence 的顺序，**同一下标就是
        同一段材料**，所以两个数组都不做过滤（缺文件 id 的片段在对应位置留 null，
        否则页码会整体错位）。evidence 为 None 时两列都写 NULL：凭常识出的题
        没有出处，NULL 比空数组诚实。
        """
        quiz_id = uuid.uuid4()
        now = datetime.now(timezone.utc)

        items = _evidence_items(evidence)
        source_ids = [item["file_id"] for item in items] or None
        source_pages = [item["page_number"] for item in items] or None

        session.add(
            Quiz(
                id=quiz_id,
                set_id=set_id,
                question=question,
                correct_answer=correct_answer,
                options=options,
                difficulty=difficulty,
                created_at=now,
                updated_at=now,
                source_chunk_ids=source_ids,
                source_pages=source_pages,
            )
        )
        await session.commit()

        return {
            "id": str(quiz_id),
            "set_id": str(set_id),
            "question": question,
            "correct_answer": correct_answer,
            "difficulty": difficulty,
            "options": options,
        }


# 全局单例
quiz_generation_service = QuizGenerationService()
