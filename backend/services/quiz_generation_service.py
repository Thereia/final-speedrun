"""题目生成服务：按勾选资料出题 + LLM 生成题目 + GLM-4 二次校验 + 重试逻辑。

## 一次「按资料出题」的完整链（docs/quiz-gen-from-materials.md）

1. **校验**：`validate_file_ids()` 在接口落库前跑，把越权/未启用/没向量/类别不符的
   文件挡在 400（§2.2）。它返回「这次真正要用的文件 id」，接口把它写进
   `quiz_sets.source_file_ids`
2. **抽样**：`sample_chunks()` 一条 SQL 按页码分层取样（§3.1），PDF 覆盖 min..max
   页，DOCX 退回按 chunk_index 等距
3. **提炼**：`prepare_quiz_sources()` 把样本交给模型提炼知识点（§3.2），落进
   `quiz_set_knowledge_points`；同一张套卡重跑时复用已有知识点，不重复烧额度
4. **分配**：一题一个知识点轮流取，同一个点最多 2 题（§4）；分配不写库，是
   「这份计划 + 已出题计数」算出来的
5. **生成**：prompt 带知识点 + 支撑片段（带页码）+ 难度 + 已出题题干（防重复），
   `max_tokens=2000`，末尾要求只返回 JSON；截断单独记日志

## 没勾资料时

`evidence=None` 且没有知识点 → prompt 与「凭常识出题」那条路径一致（老套卡、直接
建卡的调用方、测试替身都走这条），行为只在两处按规格改过：`max_tokens` 1000→2000、
prompt 末尾要求只返回 JSON（§4）。两者都由快照测试钉住。

## 为什么知识点是「按套卡」而不是「每道题重新提炼」

一题一调用一次提炼 = 题数倍的 token，而且同一张套卡里的题会挂在不同措辞的同一个
概念上。一张套卡只提炼一次，题与知识点按 `quizzes.knowledge_point_id` 关联；
`question_count` / `accuracy` 都是读时算的派生值，不进表（§3.3）。

## 产物行写入带租约条件（R3）

`_save_quiz()` 不再是一句裸 `INSERT`：它写**这个位置**（`slot`），并在同一条语句里
要求「这张卡还是我认领的、租约没过期」。三种结局不许合并——插进去了（`dict`）、
**撞槽**（这一位已被占，返回 `None`，视为完成）、**丢租约**（抛 `LeaseLost`，整批
立刻停）。`generate_quiz_with_verification()` 自己把 `LeaseLost` 原样抛出去，不让它
被「生成失败重试三次」那条路吞掉。
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Literal

import structlog
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from config import ZHIPU_OPENAI_BASE_URL, create_chat_client, get_chat_client, get_settings
from domain import FILE_CATEGORY_EXAM, FILE_CATEGORY_MATERIAL
from exceptions import (
    BadRequestError,
    DeadlineExceeded,
    NotFoundException,
    PermissionException,
    UpstreamError,
    ValidationError,
)
from services.quiz_set_service import LeaseLost
from storage.database import get_session
from storage.models import Notebook, Quiz, QuizSet, QuizSetKnowledgePoint

logger = structlog.get_logger()

# 出题数量上限在 services/quiz_set_service.py 的 MAX_REQUESTED_COUNT（接口要 400，
# 判定必须在服务层）；本文件只管「生成一道题」，不重复一份上限。

# ----------------------------------------------------------------------
# 出题 prompt 的词汇表与模板
#
# 改文案、换材料来源、换模型端点，都只动本文件开头这一块，不碰下面的流程代码。
# ----------------------------------------------------------------------

_DIFFICULTY_DESCRIPTIONS = {
    "easy": "简单（单个概念或简单操作，2-5 分钟）",
    "medium": "中等（需要多步推理或组合概念，5-10 分钟）",
    "hard": "困难（需要深入理解或综合应用，10+ 分钟）",
}

# 没给主题时的兜底值。它是 prompt 的一部分（模型据此选题材），不是空串。
_DEFAULT_TOPIC = "数据库系统"

# 各块为空时渲染结果与改造前只差两处「按规格改过的」：材料里不再要求给来源编号
# （§4 明确不要角标），末尾要求只返回 JSON。
#
# `{example_block}` 是那段 JSON 示例：凭常识出题时它是唯一的题材提示，有用；
# 按知识点出题时不带——那个示例写的是「关系数据库 1NF」，放进操作系统/编译原理
# 的题里只会把模型往数据库上带。
_QUIZ_PROMPT_TEMPLATE = """生成一道 {difficulty_desc} 的 {topic_hint} 题目。
{knowledge_point_block}{evidence_block}{avoid_block}
要求：
1. 题目是选择题或填空题
2. 返回 JSON 格式，必须包含以下字段：
   - question: 题目文本
   - correct_answer: 标准答案
   - options: 选项列表（如果是选择题）或 null（如果是填空题）
   - explanation: 解答过程或为什么这是正确答案
{grounding_requirement}{example_block}现在生成题目（只返回 JSON，不要任何解释）："""

# 凭常识出题时那段示例（与改造前逐字一致，末尾的空行就是模板里「示例」后面那一行）
_QUIZ_EXAMPLE_BLOCK = """
示例：
{
  "question": "关系数据库中，第一范式（1NF）要求...",
  "correct_answer": "属性值必须是原子的，不能再分割",
  "options": ["A) 属性值必须是原子的", "B) 任何字段都不能为空", "C) 所有字段都是主键", "D) 表必须有外键"],
  "explanation": "1NF 的定义就是要求所有属性值都是原子的..."
}

"""

# 知识点提炼 prompt（§3.2 的草稿 + 两条可选引导：出题方向、学生最近在学什么）。
# 「必须出自片段、不许造词」是硬约束：纯关键词枚举会漏掉「讲了但没写进标题」的概念，
# 而放开自由发挥就等于又回到凭常识出题。
#
# 为什么让模型回 `fragment` 编号而不是 `file_id`：真实链路上模型只见过片段正文，
# 从没见过文件 UUID（prompt 里的 `"..."` 是占位符），回显 file_id 只能靠编——实测
# 就是这么把 5 个知识点全丢光的。小整数是它答得住的东西。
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

# 难度校验用哪个模型：这是端点上的模型名，换校验模型只改这里
_GLM_VERIFY_MODEL = "glm-4"


@lru_cache(maxsize=1)
def _glm_verify_client():
    """难度校验专用的问答客户端：智谱官方端点 + `glm-4`，进程内复用一条连接池。

    为什么不复用 `get_chat_client()`：它指向的可能是 opencode-zen 之类的转发通道
    （Settings.chat_base_url），那里不一定有 `glm-4`；而校验现在打的是智谱官方
    端点，换端点等于换故障面。
    为什么不新写一个 `GlmVerifyClient`：智谱本身提供 OpenAI 兼容端点，
    再包一层就是把 ChatClient 的分类/退避/预算抄一遍。
    """
    return create_chat_client(
        base_url=ZHIPU_OPENAI_BASE_URL,
        api_key=get_settings().zhipu_api_key,
        model=_GLM_VERIFY_MODEL,
    )

# 一次难度校验的时间预算（秒）。校验只回一个单词，正常 1~3 秒；60s 是给慢网关的
# 余量，超过就是上游出了问题，不该让一道题把整张卡的预算吃光。
# 这是一次外部调用的上界；「单题总预算」见 _QUIZ_STEP_BUDGET_S。
_GLM_VERIFY_BUDGET_S = 60.0

# 一次出题调用的预算（秒）：真链路 40.5s 出 2 题（ROADMAP.md:16）⇒ 单题 ~20s，
# 而 max_tokens=32000 是「思考 + 正文」共享，慢网关上的推理模型单次可能 90s+。
# 不取 60：那会把慢网关上的正常调用判死。
_QUIZ_LLM_BUDGET_S = 150.0

# 一道题的总闸（秒）：外层 3 次 × 内层 2 次 = 最多 6 次调用。
# 540 就是 R2 §1.3 押后的 step_deadline，且必须 < 600s 租约（workers 的 lease）：
# 等于租约本身会让两个进程的边界重合，启动扫描会先判 interrupted。
# 这个数只在标记阶段（评审 R13）：等 c1 的 P99 回来再定。
_QUIZ_STEP_BUDGET_S = 540.0

# 一次知识点提炼的预算（秒）：每张套卡一次，与单题的 540s 总闸不共享。
# 输入大（5 段 × 1500 字）、输出极短（每片段 ≤2 个点）：超 120s 说明网关在排
# 长思考，而降级路径已经就位（prepare_quiz_sources 的 except），早失败比晚失败便宜。
_EXTRACT_BUDGET_S = 120.0

# 沿用改造前的 temperature 0.7
_GENERATION_TEMPERATURE = 0.7

# 提炼是「抄片段里的概念」，温度压低，输出短，省额度也更稳
_EXTRACTION_TEMPERATURE = 0.3

# 一次 LLM 调用的 budget（思考 + 正文共享）。
#
# 本机网关是推理型模型：`max_tokens` 不是「正文上限」，而是「思考 + 正文」的总
# 预算，思考长度不设上限。2000 在真实链路上被思考吃光过（实测 content_len=0、
# finish_reason=length、知识点一个都没提炼出来）。
#
# 用户 2026-11-26 明确：别为几分钱卡预算。一次给够 32000，`_ask_json` 里那条
# 「重试一次」是为了兜网关偶发，不是为了省钱。
_LLM_MAX_TOKENS = 32000

# 每个文件取几段（§3.1 的 N）。默认 5：够覆盖一章，又不至于让提炼 prompt 爆掉
SAMPLED_SEGMENTS = 5

# 同一个知识点最多出几道题（§8 已定）
MAX_QUIZZES_PER_POINT = 2

# 每个片段/页最多提炼几个知识点（§3.2 的约束 2）。与上一条同为 2 但不是同一条规则：
# 上面限的是「一个知识点出几题」，这里限的是「一页吐几个概念」
POINTS_PER_EXCERPT = 2

# 一个知识点往 prompt 里塞几段支撑片段：再多也读不出新信息，只会挤掉题干
EVIDENCE_PER_POINT = 2

# 防重复用的已出题干最多带几道（只带最近的：再多就把支撑片段挤没了）
_MAX_AVOID_QUESTIONS = 20

# 片段进 prompt 时每段最多留多少字（提炼与出题两个阶段共用）。
#
# 只裁「塞进 prompt 的字数」，不动抽样：抽样要的是页码覆盖面，prompt 要的是
# 「够模型认出概念的那一段话」。给到 1500：课件里的表格、公式、推导常被切在
# 句中，裁太狠会留下半句没意义的文本（500 字那版就是这么坑的）。
_EXCERPT_CHARS = 1500

# 会话上下文（§3.4）：只看最近这么多条消息，只回填最有用的那一小截
_CONTEXT_MESSAGES = 20
_CONTEXT_QUESTIONS = 3
_CONTEXT_PART_CHARS = 120

# 「考点分析 / 讲解 / 类比 / 对比」四类工具：学生用过它们，说明正在啃哪一章
_CONTEXT_TOOL_NAMES = (
    "exam_point_analyzer",
    "knowledge_explainer",
    "analogy_generator",
    "comparison_generator",
)

# 纯问候 / 纯确认：它们不携带「在学什么」的信息，进上下文只会污染方向
_GREETING_MAX_CHARS = 6
_GREETINGS = frozenset(
    {
        "你好", "您好", "在吗", "hi", "hello", "hey",
        "谢谢", "多谢", "感谢", "谢谢老师", "好的", "好", "嗯", "嗯嗯",
        "继续", "行", "可以", "ok", "okay", "明白", "收到", "对", "是的",
    }
)

_SOURCE_CATEGORIES = {
    "material": FILE_CATEGORY_MATERIAL,
    "past_exam": FILE_CATEGORY_EXAM,
}


# ----------------------------------------------------------------------
# 纯函数：证据形状 / prompt 渲染 / JSON 解析 / 知识点归一 / 轮流出题计划
# ----------------------------------------------------------------------


def _evidence_items(evidence: list[dict] | None) -> list[dict]:
    """把检索结果规整成出题这一层认的形状（唯一一处做字段归一）。

    契约是 ingestion.search() 的行：text / doc_title / page_number / file_id，
    抽样行还多一个 chunk_id。真实检索行里正文列叫 content，所以两个键都接；
    其余字段按原样取，缺就是 None。
    """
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
    """把要进 prompt 的正文裁到上限，超出加省略号。

    裁剪只发生在「渲染 prompt」这一步：数据库里的 chunk 全文不动，抽样也不动，
    所以页码覆盖与来源追溯到原始片段都不受影响。
    """
    content = (text_body or "").strip()
    if len(content) <= limit:
        return content
    return content[:limit] + "…"


def _render_evidence_block(items: list[dict]) -> str:
    """片段列表 → prompt 里的一段编号材料；没有材料时返回空串（prompt 不加料）。

    编号只活在 prompt 里：它是给模型看的「这几段是不同位置」，不是让答案去引用
    的角标——题干与答案里出现 [1] 这类编号是用户明确不要的（§4）。
    正文按 `_EXCERPT_CHARS` 裁剪：整页课件塞进去，推理模型的思考会把预算吃光。
    """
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
    """本题要考的知识点；没有知识点时返回空串。"""
    if not knowledge_point:
        return ""
    chapter = knowledge_point.get("chapter") or "未标注"
    point = knowledge_point.get("point") or ""
    return f"\n本题只考这一个知识点：{chapter} / {point}\n"


def _render_avoid_block(avoid_questions: list[str] | None) -> str:
    """已经出过的题干：让模型换角度，而不是把同一道题换个说法再出一遍。

    只带最近 `_MAX_AVOID_QUESTIONS` 道：一套最多 50 题，全塞进去会把支撑片段和
    知识点挤到 prompt 的角落里，「防重复」反倒盖过「按资料出题」。
    """
    questions = [q for q in (avoid_questions or []) if q][-_MAX_AVOID_QUESTIONS:]
    if not questions:
        return ""
    lines = "\n".join(f"- {question}" for question in questions)
    return f"\n这套题里已经出过的题目（不要重复，换个角度）：\n{lines}\n"


def _render_grounding_requirement(
    items: list[dict], knowledge_point: dict | None
) -> str:
    """材料/知识点在场时追加的要求。

    以前这里是「correct_answer 要给出来源编号（如 [1]）」——用户在 2026-11-26 明确
    不要题干和答案里出现角标，所以改成反向要求：不许写编号，也不许写「根据片段」。

    只有片段、没有知识点时（降级路径）再加一条「必须基于片段」：真实链路上少了
    这条，模型会拿片段当摆设、按兜底主题（数据库）出题，题目跟课件毫无关系。
    """
    lines: list[str] = []
    if knowledge_point:
        lines.append(
            f"{len(lines) + 3}. 题目必须直接考「{knowledge_point.get('point')}」这个知识点，不要扩展到别的知识点"
        )
    if items:
        lines.append(
            f"{len(lines) + 3}. 题干与答案里不要出现来源编号（不要写 [1] 这类角标），也不要写「根据片段」"
        )
        if not knowledge_point:
            lines.append(
                f"{len(lines) + 3}. 题目必须落在上面片段讲到的内容上，不要用课件之外的知识凑题"
            )
    return "\n".join(lines) + "\n" if lines else ""


def _render_topic_hint(
    topic: str | None, knowledge_point: dict | None, items: list[dict]
) -> str:
    """开头那句「生成一道 … 的 ?? 题目」里的 ??。

    优先级：知识点所在章节 → 调用方给的方向 → 「课件片段」（有片段没知识点，
    即降级路径）→ 兜底的「数据库系统」（凭常识出题）。

    有片段时绝不能落回「数据库系统」：真实链路上就是这样给编译原理的课件出了一道
    「关系数据库中主键约束」的题。
    """
    if knowledge_point:
        chapter = (knowledge_point.get("chapter") or "").strip()
        return chapter if chapter and chapter != "未标注" else "课件"
    if topic:
        return f"主题：{topic}"
    if items:
        return "课件片段"
    return _DEFAULT_TOPIC


def _render_quiz_prompt(
    *,
    difficulty: Literal["easy", "medium", "hard"],
    topic: str | None,
    evidence: list[dict] | None,
    knowledge_point: dict | None = None,
    avoid_questions: list[str] | None = None,
) -> str:
    """渲染出题 prompt。纯函数：同样的入参永远得到同一段文字。"""
    items = _evidence_items(evidence)
    return _QUIZ_PROMPT_TEMPLATE.format(
        difficulty_desc=_DIFFICULTY_DESCRIPTIONS[difficulty],
        topic_hint=_render_topic_hint(topic, knowledge_point, items),
        knowledge_point_block=_render_knowledge_point_block(knowledge_point),
        evidence_block=_render_evidence_block(items),
        avoid_block=_render_avoid_block(avoid_questions),
        grounding_requirement=_render_grounding_requirement(items, knowledge_point),
        example_block="" if knowledge_point else _QUIZ_EXAMPLE_BLOCK,
    )


def _excerpt(row: dict) -> str:
    """片段进提炼 prompt 的那一小段正文（超长截断，末尾留省略号）。"""
    return _trim(row.get("content"))


def _render_extraction_prompt(
    chunks: list[dict],
    *,
    topic: str | None = None,
    session_context: str | None = None,
) -> str:
    """渲染知识点提炼 prompt（§3.2 的草稿 + 方向/上下文引导）。"""
    excerpts = []
    for number, chunk in enumerate(chunks, start=1):
        title = chunk.get("doc_title") or "资料"
        page = chunk.get("page_number")
        where = (
            f"《{title}》第 {page} 页" if page is not None else f"《{title}》"
        )
        excerpts.append(f"[片段 {number}] {where}\n{_excerpt(chunk)}")

    topic_hint = (
        f"\n这次出题的方向是「{topic}」，优先提炼与它相关的知识点。\n" if topic else ""
    )
    # 学生最近在学什么只用来决定「优先覆盖哪个知识点」，不进题目 prompt（§3.4）
    session_hint = (
        f"\n学生最近在学：{session_context}。优先提炼这方面的知识点。\n"
        if session_context
        else ""
    )
    return _EXTRACTION_PROMPT_TEMPLATE.format(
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
    """解析模型返回的 JSON，并把「被截断」这件事单独记一条日志。

    截断率是要统计的数字（§4：先量，再决定要不要拆两次调用）。三种情况分开记：

    - `finish_reason == 'length'`：官方口径的截断
    - JSON 解析失败且尾部不是 `}`：旁证——输出没写完，多数也是被截断
    - 其它解析失败：模型就是没按 JSON 回
    """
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

    # 模型常把 JSON 包在解释文字或 ```json 里：先从文本里捞第一个对象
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


def _page_from_raw(value: object) -> int | None:
    """模型给的页码：能转成整数就用，不能就当没给。"""
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _normalize_points(
    payload: dict,
    chunks: list[dict],
) -> list[dict]:
    """模型给的知识点 → 可落库的行；不合格的全部丢掉。

    定位知识点用的是 **fragment 编号**（`[片段 N]` 里的 N），文件与页码由服务端
    从那一行片段里取：

    - 模型只见过片段正文，没见过文件 UUID；让它回显 file_id 只能靠编（真实链路
      上就把 5 个知识点全丢光了）。小整数它答得住。
    - `file_id` + `page` 仍接受（别处来的人工输入可用），但同样必须落在样本里。
    - 按片段定位时页码以**片段自己的页**为准（模型写错页码不该把知识点挂错页）；
      DOCX 没有页，`page` 恒 NULL。
    - `point` / `chapter` 按列宽截断，空 point 丢掉
    - 同一文件同一页最多 2 个（§3.2 的硬约束），同 (文件, 短语) 去重
    """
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
            # 按片段定位：页码以片段自己的页为准（模型写错页码不该挂错页）
            chunk = by_fragment.get(fragment)
            if chunk is not None:
                page = chunk.get("page_number")
        else:
            # 老的 file_id + page 寻址：页码信调用方，缺了才用片段的页
            chunk = by_file.get(str(raw.get("file_id") or "").strip())
            if chunk is not None:
                page = _page_from_raw(raw.get("page")) or chunk.get("page_number")
        if chunk is None:
            continue
        file_id = str(chunk["file_id"])
        chapter = str(raw.get("chapter") or "").strip() or "未标注"
        point = point[:200]
        chapter = chapter[:200]

        where = (file_id, page)
        if per_where.get(where, 0) >= POINTS_PER_EXCERPT:
            continue
        if (file_id, point) in seen:
            continue

        seen.add((file_id, point))
        per_where[where] = per_where.get(where, 0) + 1
        kept.append(
            {"file_id": file_id, "page": page, "chapter": chapter, "point": point}
        )

    return kept


def _support_evidence(point: dict, chunks: list[dict]) -> list[dict]:
    """给知识点挑支撑片段：同文件同页优先，其次同文件任意一段。

    抽样阶段已经把「每页一段」取回来了，所以这里只是内存里筛，不再发 SQL——
    每道题都去查一次库，题数一多就是 N+1。
    """
    file_id = str(point.get("file_id"))
    page = point.get("page")
    same_file = [chunk for chunk in chunks if str(chunk["file_id"]) == file_id]
    same_page = [chunk for chunk in same_file if chunk.get("page_number") == page]
    picked = same_page or same_file
    return picked[:EVIDENCE_PER_POINT]


def _plan_quiz_sources(
    points: list[dict],
    used: dict[str, int],
    count: int,
    per_point_limit: int = MAX_QUIZZES_PER_POINT,
) -> list[dict]:
    """轮流分配知识点：先给每个点 1 题，再给还能用的点第 2 题（§4）。

    `used` 是这张套卡里每个知识点**已经**出了几题。每一轮都从「出得最少的点」
    开始：新卡时大家都是 0，退化成按提炼顺序轮流；补缺额时则是接着上次的进度排，
    不会因为重跑一次就把前几个点出到第 2 遍。

    知识点不够时少出题，而不是把同一个点出第三次——§8 已定。
    """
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


def _is_meaningful(text_body: str | None) -> bool:
    """这句提问带不带「在学什么」的信息（纯问候/纯确认不算）。

    判据只有两条：去掉标点空白后命中问候表，或者短到两个字以内（「嗯」「啊」
    这类），都当作没有信息量。
    """
    cleaned = re.sub(r"[\s，。！？、,.!?~～…]+", "", text_body or "")
    if not cleaned:
        return False
    if cleaned.lower() in _GREETINGS:
        return False
    return len(cleaned) > 2


def _pick_session_context(rows: list[dict]) -> str | None:
    """按优先级从最近的消息里取一小段「学生在学什么」（§3.4）。

    rows 是**新→旧**。优先取最近一次考点分析/讲解/类比/对比工具那一轮的问与答；
    否则取最近 K 条有效提问；都没有就返回 None（按资料覆盖出题，不硬凑上下文）。
    """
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
        """调一次模型并解析 JSON；不成的话**同一个预算再试一次**，然后交给上层降级。

        预算一次给够（32000，见 `_LLM_MAX_TOKENS`），这里不玩「翻倍」那一套：
        重试的唯一理由是网关偶发（正文为空、回了一半就断），不是钱不够。
        时间预算（`deadline_at`）两次尝试共用：它就是调用方说的「这一小步最多多久」。

        每次调用都记一条 `quiz_llm_call`（stage / 预算 / finish_reason / 正文长度 /
        耗时）：没有这几个数字，「又截断了」「是不是慢网关」只能靠猜。
        """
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
                # 一次调用花了多久：单题「150s / 540s」这两个预算的实测来源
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

    # ------------------------------------------------------------------
    # 1. 入参校验（接口层在落库前调用）
    # ------------------------------------------------------------------

    async def validate_file_ids(
        self,
        *,
        notebook_id: str,
        user_id: str,
        source: str,
        file_ids: list[str] | None,
    ) -> list[str] | None:
        """校验并解析「这次出题用哪几份文件」（§2.2）。

        每个 file_id 必须同时满足：属于该笔记本、笔记本是当前用户的、`is_enabled`、
        `category` 与来源相符；课件还要求 `chunks.embedding` 至少有一行非空（没向量化
        的课件出不了题）。任何一个不满足 → 400，只报个数不回显 id（否则接口就成了
        「这个 id 存不存在」的探测面）。

        **向量那一条只对课件生效**：试卷/作业按页存原文、不切块也不向量化
        （`chunk_count` 恒为 0 是既有设计），拿 embedding 去卡试卷等于让试卷出题
        永远 400。前端也按这条分支决定「哪些文件置灰」。

        Returns:
            这次真正要用的文件 id 列表；None 表示不按资料出题

        Raises:
            NotFoundException: 笔记本不存在
            PermissionException: 笔记本不是当前用户的
            BadRequestError: 文件不合法，或没有可出题的课件
        """
        if source not in _SOURCE_CATEGORIES:
            raise BadRequestError(f"无效的来源：{source}")

        category = _SOURCE_CATEGORIES[source]
        # 向量是课件特有的前置条件：试卷按页存原文、不向量化（§2.1 两条完全不同的
        # 流程），拿 embedding 去卡试卷等于让试卷出题永远 400。
        need_embedding = source == "material"

        async with self._session() as session:
            nid = self._parse_uuid(notebook_id, "笔记本不存在")
            notebook = await session.get(Notebook, nid)
            if notebook is None:
                raise NotFoundException("笔记本不存在")
            if notebook.user_id != user_id:
                raise PermissionException(f"无权访问笔记本 {notebook_id}")

            allowed = await self._allowed_file_ids(
                session,
                notebook_id=nid,
                user_id=user_id,
                category=category,
                need_embedding=need_embedding,
            )

        # 去重但保持用户给的顺序：抽样与落库都按这个顺序，行为可复现
        wanted = list(dict.fromkeys(str(file_id) for file_id in (file_ids or [])))

        if not wanted:
            if source == "material" and not allowed:
                raise BadRequestError("这个笔记本没有可出题的课件")
            # 缺省 = 该笔记本、该来源下全部可用文件。试卷没有可用的就是 None：
            # 试卷流程还没接知识点（§7 读卷→仿写留到以后），不因为「没试卷」把
            # 已经有 201 行为的调用方变成 400。
            return allowed or None

        allowed_set = set(allowed)
        invalid = [file_id for file_id in wanted if file_id not in allowed_set]
        if invalid:
            # 只报个数、不回显 id：回显等于给了一个「这个 id 存不存在」的探测面
            raise BadRequestError(
                f"有 {len(invalid)} 份资料不能用来出题（未启用、没有向量或类型不符）"
            )

        return wanted

    async def _allowed_file_ids(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        user_id: str,
        category: str,
        need_embedding: bool,
    ) -> list[str]:
        """这本笔记本里「可以用来出题」的文件 id（一条 SQL，按展示名排序）。"""
        rows = (
            await session.execute(
                text(
                    """
                    SELECT f.id::text AS file_id
                    FROM notebook_files nf
                    JOIN files f ON f.id = nf.file_id
                    JOIN notebooks n ON n.id = nf.notebook_id AND n.user_id = :user_id
                    WHERE nf.notebook_id = :notebook_id
                      AND nf.is_enabled
                      AND f.user_id = :user_id
                      AND f.category = :category
                      AND (
                            CAST(:need_embedding AS boolean) = false
                         OR EXISTS (
                                SELECT 1 FROM chunks c
                                WHERE c.file_id = f.id AND c.embedding IS NOT NULL
                            )
                      )
                    ORDER BY COALESCE(nf.display_name, f.original_filename)
                    """
                ),
                {
                    "notebook_id": notebook_id,
                    "user_id": user_id,
                    "category": category,
                    "need_embedding": need_embedding,
                },
            )
        ).scalars().all()
        return [str(row) for row in rows]

    # ------------------------------------------------------------------
    # 2. 抽样（按页码分层）
    # ------------------------------------------------------------------

    async def sample_chunks(
        self,
        *,
        notebook_id: str,
        user_id: str,
        file_ids: list[str],
        segments: int = SAMPLED_SEGMENTS,
    ) -> list[dict]:
        """一条 SQL 把每个文件按页码分层，每层取一段（§3.1）。

        分层而不是 `ORDER BY chunk_index LIMIT N`：后者只会把开头几页取满，
        后面几章的知识点永远提炼不出来（用户要的是「这一章讲了什么」）。

        - PDF（有 `page_number`）：在该文件 min..max 页上等分 `segments` 段，
          每段取 chunk_index 最靠前的那一段
        - DOCX（`page_number IS NULL`）：退回按 chunk_index 等距取

        同一笔记本、同一用户、只取启用且已向量化的片段——与检索端口同一口径。
        """
        sql = """
            WITH mine AS (
                SELECT c.id AS chunk_id,
                       c.file_id,
                       c.chunk_index,
                       c.page_number,
                       c.content,
                       COALESCE(nf.display_name, f.original_filename) AS doc_title
                FROM chunks c
                JOIN files f ON f.id = c.file_id
                JOIN notebook_files nf ON nf.file_id = c.file_id
                     AND nf.notebook_id = :notebook_id
                JOIN notebooks n ON n.id = nf.notebook_id AND n.user_id = :user_id
                WHERE nf.notebook_id = :notebook_id
                  AND nf.is_enabled
                  AND f.user_id = :user_id
                  AND c.embedding IS NOT NULL
                  AND c.file_id = ANY(CAST(:file_ids AS uuid[]))
            ),
            spread AS (
                SELECT m.*,
                       MIN(m.page_number) OVER (PARTITION BY m.file_id) AS min_page,
                       MAX(m.page_number) OVER (PARTITION BY m.file_id) AS max_page,
                       ROW_NUMBER() OVER (
                           PARTITION BY m.file_id
                           ORDER BY m.page_number NULLS LAST, m.chunk_index
                       ) AS rn,
                       COUNT(*) OVER (PARTITION BY m.file_id) AS total
                FROM mine m
            ),
            bucketed AS (
                SELECT s.*,
                       CASE
                         WHEN s.page_number IS NOT NULL THEN
                           floor(
                               ((s.page_number - s.min_page) * CAST(:segments AS integer))::numeric
                               / GREATEST(s.max_page - s.min_page + 1, 1)
                           )
                         ELSE
                           floor(
                               ((s.rn - 1) * CAST(:segments AS integer))::numeric
                               / GREATEST(s.total, 1)
                           )
                       END AS segment
                FROM spread s
            )
            SELECT DISTINCT ON (file_id, segment)
                   chunk_id, file_id, doc_title, page_number, chunk_index, content
            FROM bucketed
            ORDER BY file_id, segment, page_number NULLS LAST, chunk_index
        """
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(sql),
                    {
                        "notebook_id": uuid.UUID(str(notebook_id)),
                        "user_id": user_id,
                        "file_ids": list(file_ids),
                        "segments": int(segments),
                    },
                )
            ).mappings().all()
        return [dict(row) for row in rows]

    # ------------------------------------------------------------------
    # 3. 知识点：提炼、落库、复用
    # ------------------------------------------------------------------

    async def prepare_quiz_sources(
        self,
        *,
        set_id: str,
        notebook_id: str,
        user_id: str,
        file_ids: list[str],
        count: int,
        topic: str | None = None,
    ) -> dict:
        """一套卡开跑前的资料上下文：抽样 → 知识点 → 出题计划。

        知识点提炼失败（模型把预算全花在思考上、回不了 JSON、或一个概念都没提炼
        出来）**不抛异常**：降级成「按抽样片段直接出题」，题目没有知识点指向，
        用户至少能拿到题 —— 一张卡出 0 道是最差的结果。

        Returns:
            `{"sources": [{knowledge_point|None, evidence}, ...], "note": str|None}`。
            `sources` 第 i 项就是第 i 道题的出题依据，长度可能小于 `count`
            （知识点不够时按 §8 少出题，不硬造）；`note` 是降级说明，没有降级就是 None
        """
        chunks = await self.sample_chunks(
            notebook_id=notebook_id, user_id=user_id, file_ids=file_ids
        )
        if not chunks:
            # 连片段都没有：这已经不是「降级」的问题，是勾选的资料根本没切块/没向量
            raise ValidationError("勾选的资料里没有可用的片段（可能还没向量化）")

        points = await self._load_points(set_id)
        note: str | None = None
        if not points:
            # 上下文只喂给提炼（决定优先覆盖哪个知识点），不进题目 prompt（§3.4）
            context = await self.session_context(notebook_id)
            try:
                extracted = await self._extract_knowledge_points(
                    chunks=chunks,
                    session_id=f"quiz-{set_id}",
                    topic=topic,
                    session_context=context,
                    deadline_at=time.monotonic() + _EXTRACT_BUDGET_S,
                )
            except (ValidationError, UpstreamError, DeadlineExceeded) as exc:
                # 三个都要接住：模型回了不成形的 JSON（ValidationError）、网关 429/5xx
                # 用尽重试（UpstreamError）、预算到点（DeadlineExceeded）。少接一个，
                # 一次限流就从「已降级」变成整张卡 0 道题。
                #
                # 为什么不写 except Exception：那样数据库错、编程错也会被吃成
                # 「已降级」，真 bug 变成界面上的一句提示。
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
        """这本笔记本里「学生最近在学什么」（§3.4，新→旧的最近若干条）。"""
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT role, content, selected_tools
                        FROM messages
                        WHERE notebook_id = :notebook_id
                          AND status = :status
                        ORDER BY created_at DESC, id DESC
                        LIMIT :limit
                        """
                    ),
                    {
                        "notebook_id": uuid.UUID(str(notebook_id)),
                        "status": "ok",
                        "limit": _CONTEXT_MESSAGES,
                    },
                )
            ).mappings().all()
        return _pick_session_context([dict(row) for row in rows])

    async def _extract_knowledge_points(
        self,
        *,
        chunks: list[dict],
        session_id: str | None,
        topic: str | None,
        session_context: str | None,
        deadline_at: float,
    ) -> list[dict]:
        """让模型从样本里提炼知识点，并收口成可落库的行（§3.2）。"""
        prompt = _render_extraction_prompt(
            chunks, topic=topic, session_context=session_context
        )
        payload = await self._ask_json(
            prompt,
            stage="knowledge_points",
            session_id=session_id,
            temperature=_EXTRACTION_TEMPERATURE,
            deadline_at=deadline_at,
        )
        if not isinstance(payload, dict):
            # 模型偶尔回一个数组（只看 {"knowledge_points": [...]} 的内部那层）
            payload = {"knowledge_points": payload}
        points = _normalize_points(payload, chunks)
        raw = payload.get("knowledge_points")
        logger.info(
            "quiz_knowledge_points_extracted",
            chunks=len(chunks),
            returned=len(raw) if isinstance(raw, list) else None,
            points=len(points),
        )
        return points

    async def _load_points(self, set_id: str) -> list[dict]:
        """这张套卡已经提炼过的知识点（按提炼顺序）。"""
        try:
            sid = uuid.UUID(str(set_id))
        except (ValueError, AttributeError, TypeError):
            return []
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT id, file_id, page, chapter, point
                        FROM quiz_set_knowledge_points
                        WHERE set_id = :set_id
                        ORDER BY created_at, id
                        """
                    ),
                    {"set_id": sid},
                )
            ).mappings().all()
        return [
            {
                "id": str(row["id"]),
                "file_id": str(row["file_id"]),
                "page": row["page"],
                "chapter": row["chapter"],
                "point": row["point"],
            }
            for row in rows
        ]

    async def _save_points(self, set_id: str, points: list[dict]) -> list[dict]:
        """把提炼结果写进 `quiz_set_knowledge_points`，返回带 id 的行。

        `created_at` 按提炼顺序在微秒上错开：一批行同一刻插入时，`ORDER BY
        created_at, id` 只能靠随机 uuid 决胜负，详情页的知识点顺序就每次刷新都变。
        换成「提炼顺序」既确定又是人读得懂的（按课件讲的顺序讲知识点）。
        """
        sid = uuid.UUID(str(set_id))
        now = datetime.now(timezone.utc)
        saved: list[dict] = []
        async with self._session() as session:
            for position, point in enumerate(points):
                point_id = uuid.uuid4()
                session.add(
                    QuizSetKnowledgePoint(
                        id=point_id,
                        set_id=sid,
                        file_id=uuid.UUID(str(point["file_id"])),
                        page=point["page"],
                        chapter=point["chapter"],
                        point=point["point"],
                        created_at=now + timedelta(microseconds=position),
                    )
                )
                saved.append({**point, "id": str(point_id)})
            await session.commit()
        logger.info("quiz_knowledge_points_saved", set_id=str(set_id), count=len(saved))
        return saved

    async def _point_usage(self, set_id: str) -> dict[str, int]:
        """这张套卡里每个知识点已经出了几道题（补缺额时要接着排）。"""
        try:
            sid = uuid.UUID(str(set_id))
        except (ValueError, AttributeError, TypeError):
            return {}
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT knowledge_point_id::text AS point_id, COUNT(*) AS total
                        FROM quizzes
                        WHERE set_id = :set_id AND knowledge_point_id IS NOT NULL
                        GROUP BY knowledge_point_id
                        """
                    ),
                    {"set_id": sid},
                )
            ).mappings().all()
        return {row["point_id"]: int(row["total"]) for row in rows}

    # ------------------------------------------------------------------
    # 4. 生成一道题
    # ------------------------------------------------------------------

    async def generate_quiz_with_verification(
        self,
        set_id: str,
        difficulty: Literal["easy", "medium", "hard"],
        topic: str | None = None,
        evidence: list[dict] | None = None,
        session_id: str | None = None,
        max_retries: int = 3,
        knowledge_point: dict | None = None,
        avoid_questions: list[str] | None = None,
        *,
        slot: int,
        lease_token: int,
    ) -> dict | None:
        """生成一道题目挂到套卡的第 `slot` 位，经过 GLM-4 验证，失败重试。

        流程：
        1. LLM 生成题目（带难度约束；有知识点/材料时按它们出）
        2. GLM-4 验证难度是否符合
        3. 若符合，存进 quizzes；否则重试（最多 3 次）
        4. 3 次都失败或任何步骤 LLM 调用失败，抛异常（由 worker 捕获并记成失败题）

        **事务边界**：确认套卡存在、以及每题落库，各自是一个短事务；中间的 LLM 与
        GLM 调用**不持有连接**。改前是一个事务从入口包到 commit，中间夹着三次可能
        长达数分钟的模型调用——池 20 + 溢出 10，点 20 张卡就能把库抽干，连正在流式
        输出的对话都会在 pool_timeout 之后 500。

        `slot` / `lease_token` 必填（裁决 3）：产物行写入要带「我还持有这张卡的租约」
        与「写第几位」两个条件，漏传就是数据缺陷而不是报错，所以不给默认值。

        Args:
            set_id: 题目归属的套卡。套卡必须在库里（worker 抢到 running 才会有）
            difficulty: 目标难度（easy / medium / hard），来自套卡
            topic: 题目主题（可选，用于 LLM 生成提示）
            evidence: 出题依据的材料片段（形状见 _evidence_items）。None 表示凭常识
                出题，与改造前行为一致
            session_id: 提供给网关的会话标识；None 时按套卡 + 难度推导一个稳定串
                （见 _quiz_session_id）。端点不需要该头时 ChatClient 会忽略它
            max_retries: 最多重试次数，默认 3
            knowledge_point: 这道题要考的知识点（§4 一题一点）；None 表示不限定
            avoid_questions: 这套里已经出过的题干，prompt 里用来防重复
            slot: 这道题写进套卡的哪一位（`0 … requested_count-1`）
            lease_token: 这次认领的令牌；写入被它挡住说明卡已经不归我了

        Returns:
            {
                "id": str,
                "set_id": str,
                "slot": int,
                "question": str,
                "correct_answer": str,
                "difficulty": str,
                "options": list or None
            }
            或 `None`——这个位置已经被别人占了（预期结果，不是失败）。

        Raises:
            NotFoundException: 套卡不存在（含生成途中被删；不重试，重试也没有意义）
            LeaseLost: 这张卡已经不归我了（立刻停手，不重试）
            ValidationError: 生成失败或验证失败
        """
        quiz_set_id = self._parse_uuid(set_id, "试题集不存在")

        # 只读一次存在性就把连接还掉：后面每一步都是几秒到几分钟的外部调用
        async with self._session() as session:
            exists = await session.get(QuizSet, quiz_set_id) is not None
        if not exists:
            raise NotFoundException("试题集不存在")

        # 重试期间沿用同一个会话标识：换标识等于换会话，网关侧复用会断
        session_id = _quiz_session_id(set_id, difficulty, session_id)
        # 这道题的总闸：3 次外层重试共用它，每次调用再各自被 150s 压一次。
        # 它在重试循环之外算一次，否则「3 次重试」等于把上界乘 3。
        step_deadline_at = time.monotonic() + _QUIZ_STEP_BUDGET_S

        for attempt in range(max_retries):
            try:
                # 1. LLM 生成题目（无 session：不持连接）
                generated = await self._generate_quiz_by_llm(
                    difficulty=difficulty,
                    topic=topic,
                    evidence=evidence,
                    session_id=session_id,
                    knowledge_point=knowledge_point,
                    avoid_questions=avoid_questions,
                    step_deadline_at=step_deadline_at,
                )
                logger.info(
                    "quiz_generated",
                    difficulty=difficulty,
                    attempt=attempt + 1,
                    question_len=len(generated.get("question", "")),
                )

                # 2. GLM-4 验证难度（无 session：不持连接）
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

                # 3. 验证通过，存库（_save_quiz 自己开短事务）；撞槽时返回 None
                quiz = await self._save_quiz(
                    set_id=quiz_set_id,
                    slot=slot,
                    lease_token=lease_token,
                    difficulty=difficulty,
                    question=generated["question"],
                    correct_answer=generated.get("correct_answer", ""),
                    options=generated.get("options"),
                    evidence=evidence,
                    knowledge_point=knowledge_point,
                )
                if quiz is None:
                    # 这个位置已经有题了：这一位算完成，不再重试（重试只会再撞一次）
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
                    difficulty=difficulty,
                    knowledge_point_id=quiz.get("knowledge_point_id"),
                )

                return quiz

            except (NotFoundException, LeaseLost):
                # 套卡在生成途中被删了：重试三次只会白烧三次额度，直接把 404 交出去。
                # 丢租约同理，而且更严格：R2 §6.3 要的是「立刻停、不重试」，被下面的
                # `except Exception` 接住会变成 3 次 LLM + 3 次 GLM 全烧，最后抛
                # ValidationError，worker 那条 `except LeaseLost: raise` 永远收不到。
                raise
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

    async def _generate_quiz_by_llm(
        self,
        difficulty: Literal["easy", "medium", "hard"],
        topic: str | None = None,
        evidence: list[dict] | None = None,
        session_id: str | None = None,
        knowledge_point: dict | None = None,
        avoid_questions: list[str] | None = None,
        step_deadline_at: float | None = None,
    ) -> dict:
        """调用 LLM 生成题目。

        evidence 见 _evidence_items：给了就按材料出题，不给就凭常识出题。
        knowledge_point 给了就是「这一题只考它」；avoid_questions 用来防重复。
        session_id 见 _quiz_session_id：端点要会话头时靠它路由，None 则不带。
        step_deadline_at 是这道题的**总闸**（3 次外层重试共用）；本次调用自己只拿
        `_QUIZ_LLM_BUDGET_S`，两者取小。

        Returns:
            {
                "question": str,
                "correct_answer": str,
                "options": list[str] or None,
                "explanation": str or None
            }
        """
        prompt = _render_quiz_prompt(
            difficulty=difficulty,
            topic=topic,
            evidence=evidence,
            knowledge_point=knowledge_point,
            avoid_questions=avoid_questions,
        )

        # 端点 / 模型 / 私有请求头全部来自配置，与问答链路共用同一个客户端：
        # 换模型只改 Settings，不在出题这里维护第二套地址与密钥。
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

        # 端点 / 密钥 / 模型名显式给（见 _glm_verify_client）：校验打的是智谱官方
        # 端点，不跟着对话通道走，换端点等于换故障面。
        # 调用本身还是同一个 ChatClient：分类、退避、预算、形状校验都在客户端里，
        # 这里不需要再包一层 policy（改前的裸 SDK 调用连重试都没有）。
        content = await asyncio.to_thread(
            _glm_verify_client().text,
            [{"role": "user", "content": prompt}],
            temperature=0.3,
            max_tokens=50,
            deadline_at=time.monotonic() + _GLM_VERIFY_BUDGET_S,
            stage="glm_verify",
        )
        content = content.strip().lower()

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
        *,
        set_id: uuid.UUID,
        slot: int,
        lease_token: int,
        difficulty: str,
        question: str,
        correct_answer: str,
        options: list[str] | None,
        evidence: list[dict] | None = None,
        knowledge_point: dict | None = None,
    ) -> dict | None:
        """把这一道题写进套卡的第 `slot` 位（自己开一个短事务）。

        为什么不再接收外部 session：调用方拿着连接等 LLM 回来，那段时间一条连接
        都不该占（见 generate_quiz_with_verification 的事务边界说明）。

        一个短事务里按顺序做两件事（拆成两个短事务会把「确认还在」与「插入」之间的
        竞态窗口拉大）：
        1. 按 (set_id, question) 查重——命中就不插入，直接返回已有那题（内容查重是
           **软**的，见 §5.5；位置唯一才是硬的）
        2. 一条 `INSERT … SELECT … WHERE 租约条件` + `ON CONFLICT (set_id, slot)
           DO NOTHING`，0 行时再回库判定是哪一种

        **三种结局，不许合并**：

        | 结局 | 返回 | 为什么不能合并 |
        |---|---|---|
        | 插进去了 | `dict` | — |
        | 撞槽（这一位已被占） | `None`，视为这一位已完成 | 它是**预期结果**，不是错误；抛出去会被 `_track` 的 done 回调记成「崩溃」 |
        | 丢租约（这卡不归我了） | 抛 `LeaseLost` | 吞成 `None` 会让管线继续为别人出题、继续烧额度 |

        `slot` 与 `lease_token` 必填、无默认值：默认 `None` 会变成「静默留一个空位」，
        那是数据缺陷而不是报错。漏传在第一次跑就炸（Python 自己抛 TypeError），显式
        传 None 由下面两行抛 ValueError。

        source_chunk_ids 与 source_pages 都按 evidence 的顺序，**同一下标就是
        同一段材料**，所以两个数组都不做过滤（缺文件 id 的片段在对应位置留 null，
        否则页码会整体错位）。evidence 为 None 时两列都写 NULL：凭常识出的题
        没有出处，NULL 比空数组诚实。

        `source_chunk_ids` 优先写真正的 chunk id（抽样行带 chunk_id），取不到才退回
        文件 id：老的调用方只给 file_id，那时这一列的含义与改造前一致。
        """
        if not isinstance(slot, int) or isinstance(slot, bool) or slot < 0:
            raise ValueError(f"slot 必须是非负整数：{slot!r}")
        if not isinstance(lease_token, int) or isinstance(lease_token, bool):
            raise ValueError(f"lease_token 必须是整数：{lease_token!r}")

        quiz_id = uuid.uuid4()
        now = datetime.now(timezone.utc)

        items = _evidence_items(evidence)
        # JSONB 只吃 JSON 能表示的值：chunk/file id 是 UUID 对象，这里统一成字符串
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
            options=options,
            difficulty=difficulty,
            created_at=now,
            updated_at=now,
            source_chunk_ids=source_ids,
            source_pages=source_pages,
            source_file_id=_optional_uuid(source_file_id),
            knowledge_point_id=_optional_uuid(point_id),
        )

        # 一条语句两件事：租约条件（我**现在**还有没有资格为这张卡写产物）与
        # `ON CONFLICT`（一个位置只有一道题）。分两步就是先查后改，R2 §3.3 已否。
        #
        # 租约条件写在 `WHERE` 里、与插入同一条语句；`lease_expires_at > now()` 不写
        # COALESCE——NULL 与任何值比较都不成立，「没有租约就没有持有者」正是想要的
        # 语义。`FROM quiz_sets s` 只是普通 SELECT 读快照，不取行锁，不跟认领/心跳抢。
        #
        # JSONB 三列必须 `CAST(... AS jsonb)` 且先在 Python 里 `json.dumps`：走 ORM 时
        # 类型系统代劳，裸 SQL 没人代劳。这是本方法最容易在运行期才炸的一处。
        insert_sql = text(
            """
            INSERT INTO quizzes (
                id, set_id, slot, question, correct_answer, options, difficulty,
                created_at, updated_at, source_chunk_ids, source_pages,
                source_file_id, knowledge_point_id
            )
            SELECT :id, :set_id, :slot, :question, :correct_answer,
                   CAST(:options AS jsonb), :difficulty,
                   :created_at, :updated_at,
                   CAST(:source_chunk_ids AS jsonb), CAST(:source_pages AS jsonb),
                   :source_file_id, :knowledge_point_id
              FROM quiz_sets s
             WHERE s.id = :set_id
               AND s.status = 'running'
               AND s.lease_token = :lease_token
               AND s.lease_expires_at > now()
            ON CONFLICT (set_id, slot) DO NOTHING
            RETURNING id, slot
            """
        )
        params = {
            "id": quiz_id,
            "set_id": set_id,
            "slot": int(slot),
            "question": question,
            "correct_answer": correct_answer,
            "options": _json_or_none(options),
            "difficulty": difficulty,
            "created_at": now,
            "updated_at": now,
            "source_chunk_ids": _json_or_none(source_ids),
            "source_pages": _json_or_none(source_pages),
            "source_file_id": quiz.source_file_id,
            "knowledge_point_id": quiz.knowledge_point_id,
            "lease_token": int(lease_token),
        }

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
                # 同一道题的**内容**已经有行了（并发排期 / 软约束失效）：不插入，
                # 返回已有的。它与「撞槽」「丢租约」是三件不同的事（§5.5）。
                logger.info(
                    "quiz_duplicate_skipped",
                    set_id=str(set_id),
                    quiz_id=str(existing.id),
                )
                return _quiz_row(existing)

            written = (await session.execute(insert_sql, params)).mappings().first()
            await session.commit()

        if written is not None:
            return _quiz_row(quiz)

        # 0 行：租约被挡、位置被占、卡没了，三者要先回库问清楚再决定
        state = await self._settle_rejected_insert(
            set_id=set_id, slot=slot, lease_token=lease_token
        )
        if state == "slot_taken":
            return None
        # `LeaseLost` 在 `async with self._session()` 之外抛：`get_session` 的异常路径
        # 会打一条 `database_session_error` 的 ERROR，而租约丢失是正常竞态
        # （R2 §6.3），不该伪装成数据库故障。
        raise LeaseLost(f"租约已失效：{set_id}（令牌 {lease_token}）")

    async def _settle_rejected_insert(
        self, *, set_id: uuid.UUID, slot: int, lease_token: int
    ) -> str:
        """插入 0 行时判定属于哪一种；返回 `"slot_taken"` 或抛异常。

        顺序不能换：租约已丢 **且** 位置已占时，正确答案是 `LeaseLost`——卡不归我
        了，不该因为「位置被占」而假装完成。
        """
        async with self._session() as session:
            row = (
                (
                    await session.execute(
                        text(
                            """
                            SELECT s.status,
                                   s.lease_token,
                                   s.lease_expires_at > now() AS lease_alive,
                                   EXISTS (
                                       SELECT 1 FROM quizzes q
                                        WHERE q.set_id = s.id AND q.slot = :slot
                                   ) AS slot_taken
                              FROM quiz_sets s
                             WHERE s.id = :set_id
                            """
                        ),
                        {"set_id": set_id, "slot": int(slot)},
                    )
                )
                .mappings()
                .first()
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
        # 防御分支：三种条件都不成立却插不进去，说明有别的东西在挡（约束、触发器）
        logger.error(
            "quiz_save_unexplained",
            set_id=str(set_id),
            slot=int(slot),
            lease_token=int(lease_token),
        )
        raise LeaseLost(f"插入被挡且原因不明：{set_id}（令牌 {lease_token}）")


def _quiz_row(quiz: Quiz) -> dict:
    """题目行的对外形状：接口与 worker 只认这一份字段（新插入与查重命中共用）。"""
    return {
        "id": str(quiz.id),
        "set_id": str(quiz.set_id),
        "slot": quiz.slot,
        "question": quiz.question,
        "correct_answer": quiz.correct_answer,
        "difficulty": quiz.difficulty,
        "options": quiz.options,
        "knowledge_point_id": (
            str(quiz.knowledge_point_id) if quiz.knowledge_point_id else None
        ),
    }


def _json_or_none(value: object):
    """JSONB 列的绑定参数：`None` 原样给 SQL 的 NULL，其余先 `json.dumps`。

    裸 SQL 没有人替我们做类型转换（走 ORM 时由类型系统代劳），所以这里与
    `CAST(:x AS jsonb)` 是一对，缺一个就在运行期炸在「写题行」这一步上，而那会
    被 worker 记成「这一题生成失败」。
    """
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False)


def _optional_uuid(value: object) -> uuid.UUID | None:
    """能转成 UUID 就转，转不了就给 None（不让一个坏 id 把整道题写废）。"""
    if value in (None, ""):
        return None
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


# 全局单例
quiz_generation_service = QuizGenerationService()
