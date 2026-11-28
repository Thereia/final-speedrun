"""题目生成服务：按勾选资料出题 + LLM 生成题目 + 失败重试。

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
5. **生成**：prompt 带知识点 + 支撑片段（带页码）+ 已出题题干（防重复），
   `max_tokens=32000`，末尾要求只返回 JSON；截断单独记日志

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

import structlog
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from config import get_chat_client
from domain import FILE_CATEGORY_EXAM, FILE_CATEGORY_MATERIAL
from exceptions import (
    BadRequestError,
    DeadlineExceeded,
    NotFoundException,
    PermissionException,
    UpstreamError,
    ValidationError,
)
from services.answer_text import normalize_answer, normalize_question
from services.exam_split_service import EXAM_LAYOUT_BY_QUESTION, ExamSplitService
from services.quiz_set_service import LeaseLost
from storage.database import get_session
from storage.models import Notebook, Quiz, QuizSet, QuizSetKnowledgePoint

logger = structlog.get_logger()


class DuplicateQuizError(Exception):
    """这道题干与这套里已有的题重复了（归一化后全等）。

    为什么不继续「返回已有那一题的行」：调用方无法区分「插进去了」与「重复了」，而这两
    件事的下一步动作相反（一个收工、一个重问）。合并成一个返回值，就是把这个判断藏进
    调用方的猜——改前正是这么做的：槽位空着、`generated_count` 却 +1、`failed_count` 不
    增，卡片显示 `partial` 而没有任何原因。
    """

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

# 出题数量上限在 services/quiz_set_service.py 的 MAX_REQUESTED_COUNT（接口要 400，
# 判定必须在服务层）；本文件只管「生成一道题」，不重复一份上限。

# ----------------------------------------------------------------------
# 出题 prompt 的词汇表与模板
#
# 改文案、换材料来源、换模型端点，都只动本文件开头这一块，不碰下面的流程代码。
# ----------------------------------------------------------------------

# 没给主题时的兜底值。它是 prompt 的一部分（模型据此选题材），不是空串。
_DEFAULT_TOPIC = "数据库系统"

# 题型是「允许哪些」：每一道题由 worker 按**绝对 slot** 取一个类型传进来，prompt 的
# 要求段按这个类型分支，产物就不必再靠模型自觉（§6.7）。
#
# 要求段的条数随题型变，所以「接地要求」的编号由调用方算好传进来（`grounding_start`），
# 不再用 `len(lines)+3` 那种猜。
_QUIZ_PROMPT_TEMPLATE = """生成一道 {topic_hint} 题目。
{knowledge_point_block}{evidence_block}{blocked_block}{avoid_block}
要求：
{requirement_block}{grounding_requirement}{example_block}现在生成题目（只返回 JSON，不要任何解释）："""

# 选择题的要求段（第 2、3 条是**判分要求**，不是审美：选项与 correct_answer 必须能逐字
# 对上，否则选对了也会判错——见 §8 那个真踩到的 bug）。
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

_QUIZ_REQUIREMENTS = {
    "single_choice": _QUIZ_CHOICE_REQUIREMENTS,
    "fill_blank": _QUIZ_FILL_REQUIREMENTS,
}

# 示例块按题型分开，两个都**不带 `A) ` 前缀**：改造前那段示例教的正是错误写法
# （options 带前缀、correct_answer 裸文本），模型照抄就制造出「选中正确选项判错」。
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

_QUIZ_EXAMPLES = {
    "single_choice": _QUIZ_EXAMPLE_CHOICE,
    "fill_blank": _QUIZ_EXAMPLE_FILL,
}

# 允许生成的题型。顺序与 `services/quiz_set_service.QUIZ_TYPES` 一致（同一份语义只写
# 一份名字）；这里再列一次是因为 prompt 渲染属于本文件，不该为一个常量反向依赖。
QUIZ_TYPES = ("single_choice", "fill_blank")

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

# 按节分题的提炼模板：**不问 chapter**。节路径由服务端从 `chunks.heading_path` 取，
# 让模型再猜一遍章节名只会多一个可能错的字段（§2.5）。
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

# 试卷的提炼模板：角色换成阅卷老师，问的是「这一页考的是什么」。chapter 固定「未标注」
# （试卷没有章节），页码由服务端从片段行取，所以也不问 page。
_EXAM_EXTRACTION_PROMPT_TEMPLATE = """你在帮学生根据往年试卷复习。下面是一份试卷的几页。
{topic_hint}{session_hint}
{excerpts}

请以阅卷老师的视角，概括**每一页考的是什么**，返回 JSON：
{{"knowledge_points": [
  {{"fragment": 1, "point": "进程调度算法的比较"}}
]}}

约束：
1. point 是一个考点短语（不超过 15 字），必须是这一页真的在考的内容
2. 每个片段最多提炼 2 个考点；读不出考点就跳过它
3. fragment 是上面 [片段 N] 的编号，只能取 1 到 {fragment_count}，不要自己编
4. 只返回 JSON，不要解释"""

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

# 「把勾选资料整理成出题计划」这一步的预算（秒），Q2 起包含文件级清单的现场提炼。
# 300 = 多文件并行的整批兜底（plan §2.2）：单文件内部还有每批 120s 的收敛，所以
# 300 是**上界**而不是「每个文件 300」。worker 用 `monotonic() + 它` 算好终点传进
# `prepare_quiz_sources`，再逐层传下去——**不用 `asyncio.wait_for`**：两层各算各的
# 超时，上界会变成乘法，而 `call_with_policy` 已经按 `deadline_at` 收敛。
_SOURCES_BUDGET_S = 300.0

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

# 同一节最多出几道题。与上一条同为 2 但不是同一条规则：上面限的是「一个知识点出几题」，
# 这里限的是「一节出几题」。一节最多吐 2 个知识点（POINTS_PER_EXCERPT），不设节上限
# 就会出到 4 题，而「这章考了 4 道、那章 0 道」正是按节分题要修的毛病。
MAX_QUIZZES_PER_SECTION = 2

# 每节取几段证据：首段 + 中间段（≥2 段时恰好 2 段）。够了——再多也读不出新信息，
# 只会把 prompt 挤满。
EVIDENCE_PER_SECTION = 2

# 薄弱节的最小尝试次数：一节通常只出 1–2 题，一次手滑就是 100% 错误率，而这一节此后
# 再也不会多出题 → 样本永远是 1 → 它会**永久**霸占薄弱名额。≥2 要求至少两次独立证据。
# 不取 3：一张 5 题的卡里一节平均 1–2 题，要求 3 等于「上线后头几张卡永远没有薄弱节」。
MIN_WEAKNESS_ATTEMPTS = 2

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

    `question_label` 是试卷按题出题时那一题的标签（「第 3 题（第 2 问）」）：它有两个
    用处——prompt 的题材提示（`_render_topic_hint`）与 `quizzes.source_question_label`
    的抄写。其它来源的片段没有这个键，取到 None 就是「不是按题出的」。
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
                "question_label": row.get("question_label"),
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


def _render_blocked_block(blocked_question: str | None) -> str:
    """上一版撞了重复：把**那道题**单独摆出来，要求换考法。

    为什么独立于 avoid 块、而且放在它**前面**：avoid 块只带最近 20 道，撞车的那道题
    很可能已经被后面的题挤出 20 名之外——那时模型看到的只有「别再重复」和一堆新题，
    根本不知道是哪一道挡住了它。
    """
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
    """这道题干是不是这一套里已经有的（归一化后全等）。命中时返回已有的那道。

    主判据在内存里：`_save_quiz` 的 SQL 查重只能按原文相等（除非加表达式索引，本单不
    加），而模型换个空格、换个题号前缀就能绕过它。两条路收敛到同一个异常，行为一致。
    """
    normalized = normalize_question(question)
    if not normalized:
        return None
    for other in known_questions or []:
        if other and normalize_question(other) == normalized:
            return other
    return None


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
    items: list[dict], knowledge_point: dict | None, start: int = 4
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


def _render_topic_hint(
    topic: str | None,
    knowledge_point: dict | None,
    items: list[dict],
    source: str = "material",
) -> str:
    """开头那句「生成一道 … 的 ?? 题目」里的 ??。

    优先级：按题出的试卷 → 按页出的试卷 → 知识点所在章节 → 调用方给的方向 →
    「课件片段」（有片段没知识点，即降级路径）→ 兜底的「数据库系统」（凭常识出题）。

    有片段时绝不能落回「数据库系统」：真实链路上就是这样给编译原理的课件出了一道
    「关系数据库中主键约束」的题。
    """
    # 试卷先判，且**按路径分支**（P2 §6.3）：按题出题时引用是「第 3 题（第 2 问）」，
    # 按页出题还是「第 N 页」。两条路都落不到下面那支（试卷没有 chapter）。
    if source == "past_exam":
        label = next(
            (item["question_label"] for item in items if item.get("question_label")),
            None,
        )
        if label:
            return f"试卷{label}"
        page = next(
            (item["page_number"] for item in items if item["page_number"] is not None),
            None,
        )
        return f"试卷第 {page} 页" if page is not None else "这套试卷"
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
    topic: str | None,
    evidence: list[dict] | None,
    knowledge_point: dict | None = None,
    avoid_questions: list[str] | None = None,
    quiz_type: str = "single_choice",
    source: str = "material",
    blocked_question: str | None = None,
) -> str:
    """渲染出题 prompt。纯函数：同样的入参永远得到同一段文字。

    `quiz_type` 决定要求段与示例块（§6.7）；`source` 只影响开头那句题材提示
    （试卷写成「这套试卷 / 试卷第 N 页」，不落回「数据库系统」）。
    """
    items = _evidence_items(evidence)
    requirement = _QUIZ_REQUIREMENTS.get(quiz_type, _QUIZ_CHOICE_REQUIREMENTS)
    return _QUIZ_PROMPT_TEMPLATE.format(
        topic_hint=_render_topic_hint(topic, knowledge_point, items, source),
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
    """片段进提炼 prompt 的那一小段正文（超长截断，末尾留省略号）。"""
    return _trim(row.get("content"))


def _render_extraction_prompt(
    chunks: list[dict],
    *,
    topic: str | None = None,
    session_context: str | None = None,
    mode: str = "material",
) -> str:
    """渲染知识点提炼 prompt（§3.2 的草稿 + 方向/上下文引导 + 三种模式）。

    `mode` 只换模板与片段抬头，不改流程：
    - `material`：按页码分层的退回路径，chapter 由模型给（今天它给得像样）
    - `section`：按节分题路径，节路径由服务端填（模型不用猜 chapter）
    - `exam`：试卷，角色是阅卷老师，问「这一页考的是什么」
    """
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
    # 学生最近在学什么只用来决定「优先覆盖哪个知识点」，不进题目 prompt（§3.4）
    session_hint = (
        f"\n学生最近在学：{session_context}。优先提炼这方面的知识点。\n"
        if session_context
        else ""
    )
    template = _EXTRACTION_PROMPT_TEMPLATE
    if mode == "section":
        template = _SECTION_EXTRACTION_PROMPT_TEMPLATE
    elif mode == "exam":
        template = _EXAM_EXTRACTION_PROMPT_TEMPLATE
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


def _coerce_quiz_type(generated: dict, wanted: str) -> dict:
    """模型给的题与请求类型不符时**降级，不丢弃**（§6.5）。

    判据只有一条：`options` 是不是 ≥2 个的字符串列表（能不能当选择题做）。
    降级后的题仍然是可判分的合法题，只是题型可能不在勾选集合里——这比空一个位置好：
    重问要多烧一次 150s 调用，丢弃要让用户看到 4/5。
    """
    options = generated.get("options")
    as_choice = isinstance(options, list) and len(options) >= 2
    produced = "single_choice" if as_choice else "fill_blank"
    if produced != wanted:
        logger.info(
            "quiz_type_degraded",
            wanted=wanted,
            produced=produced,
            question_len=len(str(generated.get("question") or "")),
        )
    if not as_choice:
        # 选择缺少可用选项（空列表 / 只有 1 个）→ 当填空题存
        return {**generated, "options": None}
    # 要填空却拿回选项：**保留 options 当选择题存**。丢掉它就变成填空题，与「当选择
    # 存」自相矛盾（施工单 §6.5 那格的措辞如此，这里按语义取「选择题」这一半）。
    return generated


def _options_fit_answer(options: list[str] | None, correct_answer: str) -> bool:
    """选项里有没有「就是答案」的那一项（归一化后相等或互为子串）。

    判分归一化（§8）已经让前缀差异不影响判分，但「正确答案根本不在选项里」是另一种失败：
    那时用户选哪个都错，只能靠这一层兜住。**最宽的判定**是互含：`原子的` 与
    `属性值必须是原子的` 算匹配——判分归一化之后这两者确实会被判成不同答案，但作为
    「这道选择题还能不能做」的判据，互含已经足够，收紧只会把可判的题降级掉。
    """
    answer = normalize_answer(correct_answer)
    if not answer:
        return False
    for option in options or []:
        normalized = normalize_answer(option)
        if not normalized:
            continue
        if normalized == answer or normalized in answer or answer in normalized:
            return True
    return False


def _page_from_raw(value: object) -> int | None:
    """模型给的页码：能转成整数就用，不能就当没给。"""
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def question_label(number: int, sub_number: int) -> str:
    """试卷的题 → 引用文案「第 3 题（第 2 问）」（P2 §3.6）。

    这不是展示层的小事：`quizzes.exam_question_id` 是 `ON DELETE SET NULL`，重切删旧题
    之后那个指针就没了。标签在写题行时**抄下来**，所以「引用第 3 题」不会变成「（未知）」
    ——与 `source_pages` / `source_chunk_ids` 拷贝而不是 join 是同一个理由。

    长度上限 20（列宽）：`第 12 题（第 12 问）` 是 15 个字。
    """
    if sub_number:
        return f"第 {number} 题（第 {sub_number} 问）"
    return f"第 {number} 题"


def _normalize_points(
    payload: dict,
    chunks: list[dict],
    mode: str = "material",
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
    - 同**一个单元**（节 / 页）最多 2 个（§3.2 的硬约束），同 (文件, 短语) 去重
    - `mode` 决定 `chapter` 与 `section_idx` 从哪来：`section` 用片段的
      `heading_path`（不信模型给的章节名），`exam` 固定「未标注」且 `section_idx`
      留 NULL（页级薄弱点留给 Q3，不拿 page 冒充节）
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
        section_idx = chunk.get("section_idx")
        if mode == "section":
            # 章节名由服务端从这一节的 heading_path 取（§2.5）：模型给的章节名在
            # 56 个二级标题的课件上常常只是同一个词，而完整路径能看出属于哪一章
            chapter = (chunk.get("heading_path") or "").strip() or "未标注"
            page = chunk.get("page_number")
            section_idx = section_idx if section_idx is not None else None
        elif mode == "exam":
            chapter = "未标注"
            section_idx = None
        else:
            chapter = str(raw.get("chapter") or "").strip() or "未标注"
            section_idx = None
        point = point[:200]
        chapter = chapter[:200]

        # 上限按**单元**算，不按 (文件, 页)：DOCX 没有页码，按页算等于「每个文件最多
        # 2 个知识点」，按节分题就直接出不了题了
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
    """给知识点挑支撑片段：同**单元**优先（同节 / 同页），其次同文件任意一段。

    抽样阶段已经把证据取回来了，所以这里只是内存里筛，不再发 SQL——每道题都去查一次
    库，题数一多就是 N+1。

    按节分题时先比 `section_idx`：DOCX 没有页码，只比页会让整份文件的片段都算「同页」，
    题目就可能配上另一节的内容。
    """
    band = _point_band(point)
    same_file = [chunk for chunk in chunks if str(chunk["file_id"]) == str(point.get("file_id"))]
    same_unit = [chunk for chunk in same_file if _unit_key(chunk) == band]
    picked = same_unit or same_file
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


def _unit_key(unit: dict) -> tuple[str, int | None]:
    """单元（节 / 试卷页）的身份：`(文件 id, 节号或页号)`。

    这一对就是全部聚合的键：`_section_usage`（这张卡已经在哪些节出过题）、
    `_weak_sections`（答题历史按节聚合）、以及知识点落库时的 `section_idx`。

    两种单元的字段名不同（`section_idx` / `page_number`），这里收口一次：往上层传的
    永远是这一对，不再各处判断「这是件课件还是试卷」。
    """
    if unit.get("section_idx") is not None:
        return (str(unit["file_id"]), int(unit["section_idx"]))
    # 两种形状都要认：chunk 行叫 `page_number`，知识点行（`_load_points`）叫 `page`。
    # 只认前者的话，试卷的知识点会全落到「第 0 页」这个键上，配额永远找不到自己的点
    page = unit.get("page_number")
    if page is None:
        page = unit.get("page")
    return (str(unit["file_id"]), int(page) if page is not None else 0)


def _point_band(point: dict) -> tuple[str, int | None]:
    """知识点属于哪个单元：有 `section_idx` 按节，否则按页（试卷就是这么归的）。

    与 `_unit_key` 必须给出同一对值，否则「按节分题」会静默漏掉整节（知识点算到了
    另一个键上，配额找不到自己的点，只能少出题）。
    """
    return _unit_key(point)


def _qualifies_as_weak(info: dict) -> bool:
    """这一节算不算薄弱：至少 2 次独立证据，且真的错过。

    - `attempted < MIN_WEAKNESS_ATTEMPTS`：一节通常只出 1–2 题，一次手滑就是 100% 错误率，
      而这一节此后再也不会多出题 → 样本永远是 1 → 它会**永久**霸占薄弱名额。
    - `wrong == 0`：一题没错的节不是薄弱节，它只是「做过的节」。不排掉的话，薄弱名额会
      被「做过且全对」的节占满（排序键里错误率为 0 的节照样能入选）。

    判定只写这一处：`_weak_sections`（SQL 层）与 `_plan_section_quotas`（排序层）都调它。
    """
    return (
        int(info.get("attempted") or 0) >= MIN_WEAKNESS_ATTEMPTS
        and int(info.get("wrong") or 0) > 0
    )


def _spread_indexes(size: int, picks: int) -> list[int]:
    """在 `0..size-1` 上等距取 `picks` 个下标，**两端都取到**。

    为什么不是施工单写的 `floor(k*S/M)`：那个式子永远取不到最后一个（S=12、M=4 时是
    0/3/6/9），而这条规则存在的理由正是「别把题挤在开头」。A1 的判据
    （`min(section_idx) <= 1`、`max >= 10`）也只有两端都取到才成立。
    `picks == size` 时退化成每个都取一次。
    """
    if picks <= 0:
        return []
    if picks == 1:
        return [0]
    return [(k * (size - 1)) // (picks - 1) for k in range(picks)]


def _plan_section_quotas(
    units: list[dict],
    count: int,
    used_sections: dict[tuple[str, int | None], int] | None = None,
    weak_sections: dict[tuple[str, int | None], dict] | None = None,
) -> list[dict]:
    """把「要出几题」摊到节（或试卷页）上；返回 `[{unit…, quota}]`，`sum(quota) <= count`。

    三条规则按优先级串起来（§2.2 + §7.4）：

    1. **覆盖轮每份文件先占 1 节**（`N >= F` 时）：勾了 3 份资料，题目全来自第 1 份
       等于没勾。`N < F` 时名额不够，只能挑——含薄弱节的文件排在前面，先取它的薄弱节。
    2. **薄弱节优先占位、上限一半**：`ceil(N/2)`。没有上限时，一个错得多的节会吃掉
       全部名额，这套题就不再覆盖资料、只覆盖错的题。
    3. **其余名额等距铺开**：`S >= 剩余` 时在未入选的单元上等距取；`S < 剩余` 时先把
       每个单元各给 1 题，再按「薄弱优先、其次 `char_total` 降序」补第 2 题。

    `used_sections` 是这张卡**已经**出过几题：到达 `MAX_QUIZZES_PER_SECTION` 的单元
    不再入选（否则补缺额又会把前几节填满，后面的节永远没题）。

    冷启动（`weak_sections` 为空）不是一条 `if` 分支：同一个函数、同一段循环，只是薄弱
    列表没有元素，排序键自然退化成文档序 / `char_total`。
    """
    if count <= 0 or not units:
        return []

    used = used_sections or {}
    weak = weak_sections or {}

    # 去重 + 过滤掉已经填满的单元；保持文档序（`list_sections` 已按请求的文件顺序重排）
    unit_by_key: dict[tuple[str, int | None], dict] = {}
    order: list[tuple[str, int | None]] = []
    for unit in units:
        key = _unit_key(unit)
        if key in unit_by_key:
            continue
        if used.get(key, 0) >= MAX_QUIZZES_PER_SECTION:
            continue
        unit_by_key[key] = unit
        order.append(key)
    if not order:
        return []

    def room(key) -> int:
        return MAX_QUIZZES_PER_SECTION - used.get(key, 0)

    quotas: dict[tuple[str, int | None], int] = {key: 0 for key in order}

    def assigned() -> int:
        return sum(quotas.values())

    def remaining() -> int:
        return count - assigned()

    def take_coverage(key) -> bool:
        """覆盖轮：每个单元最多 1 题（第二题留给第二轮的排序规则）。"""
        if remaining() <= 0 or quotas.get(key, 0) >= 1 or room(key) < 1:
            return False
        quotas[key] += 1
        return True

    # 薄弱排序：错误率降序 → 出错数降序 → 文档序。样本不足的节不算薄弱（§7.3）。
    ranked_weak = sorted(
        (
            (key, info)
            for key, info in weak.items()
            if key in quotas and _qualifies_as_weak(info)
        ),
        key=lambda pair: (
            -int(pair[1]["wrong"]) / max(int(pair[1]["attempted"]), 1),
            -int(pair[1]["wrong"]),
            order.index(pair[0]),
        ),
    )
    weak_order = [key for key, _ in ranked_weak]
    weak_cap = (count + 1) // 2  # ceil(N/2)
    weak_taken = 0

    files: list[str] = []
    by_file: dict[str, list] = {}
    for key in order:
        by_file.setdefault(key[0], []).append(key)
        if key[0] not in files:
            files.append(key[0])

    if count >= len(files):
        # ① 每份文件先占 1 节（取该文件的首个未入选单元；这一步不看薄弱名单）
        for file_id in files:
            if remaining() <= 0:
                break
            for key in by_file[file_id]:
                if take_coverage(key):
                    break
        # ② 剩余名额里先放薄弱节，最多占 ceil(N/2)（含上一步意外重合的那一个）
        weak_taken = sum(quotas.get(key, 0) for key in weak_order)
        for key in weak_order:
            if remaining() <= 0 or weak_taken >= weak_cap:
                break
            if take_coverage(key):
                weak_taken += 1
    else:
        # ② `N < F`：名额不够，必须挑。含薄弱节的文件排前面，先取它的薄弱节 ——
        # 这一步是唯一允许「薄弱节压过每文件 1 节」的地方。
        weak_files = []
        for key in weak_order:
            if key[0] not in weak_files:
                weak_files.append(key[0])
        ordered_files = weak_files + [f for f in files if f not in weak_files]
        for file_id in ordered_files:
            if remaining() <= 0:
                break
            weak_key = next(
                (key for key in by_file[file_id] if key in weak_order), None
            )
            if weak_key is not None and weak_taken < weak_cap and take_coverage(weak_key):
                weak_taken += 1
                continue
            for key in by_file[file_id]:
                if take_coverage(key):
                    break

    # ③ 等距铺开其余名额。薄弱名额已经用满时，只在**非薄弱节**上抽：上限的意义就是
    # 「一半补弱、一半覆盖」，如果等距抽又把薄弱节填进来，上限等于没写。
    pool = [key for key in order if quotas.get(key, 0) == 0]
    if weak_taken >= weak_cap:
        covered = [key for key in pool if key not in weak_order]
        if covered:
            pool = covered
    if remaining() > 0 and pool:
        slots_left = remaining()
        if slots_left <= len(pool):
            for index in _spread_indexes(len(pool), slots_left):
                quotas[pool[index]] += 1
        else:
            for key in pool:
                take_coverage(key)

    # ④ 还不够（单元少于题数的一半）：按「薄弱优先、其次 char_total 降序」补第 2 题
    if remaining() > 0:
        weak_set = set(weak_order)

        def second_key(key):
            unit = unit_by_key[key]
            return (
                0 if key in weak_set else 1,
                -int(unit.get("char_total") or 0),
                order.index(key),
            )

        for key in sorted(order, key=second_key):
            if remaining() <= 0:
                break
            spare = room(key) - quotas.get(key, 0)
            if spare <= 0:
                continue
            quotas[key] += min(spare, remaining())

    return [
        {**unit_by_key[key], "quota": quotas[key]}
        for key in order
        if quotas[key] > 0
    ]


def _plan_quizzes_by_section(
    points: list[dict],
    quotas: list[dict],
    used: dict[str, int] | None = None,
    per_point_limit: int = MAX_QUIZZES_PER_POINT,
) -> list[dict]:
    """把「节配额」摊成具体的题计划：一节内轮流用自己的知识点。

    `used` 是每个知识点**已经**出了几题（补缺额时接着上次排）。一节的知识点用完
    就少出题——不硬造，也不去别的节借知识点（那样「这题考哪一节」就又说不清了）。
    """
    remaining_per_point = dict(used or {})
    by_band: dict[tuple[str, int | None], list[dict]] = {}
    for point in points:
        by_band.setdefault(_point_band(point), []).append(point)

    plan: list[dict] = []
    for unit in quotas:
        key = _unit_key(unit)
        own = by_band.get(key) or []
        if not own:
            logger.warning(
                "quiz_section_without_points", file_id=key[0], index=key[1]
            )
            continue
        assigned = 0
        cursor = 0
        idle = 0
        while assigned < int(unit["quota"]) and idle < len(own):
            point = own[cursor % len(own)]
            point_id = str(point["id"])
            if remaining_per_point.get(point_id, 0) < per_point_limit:
                plan.append(point)
                remaining_per_point[point_id] = (
                    remaining_per_point.get(point_id, 0) + 1
                )
                assigned += 1
                idle = 0
            else:
                idle += 1
            cursor += 1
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


def _quiz_session_id(set_id: str, session_id: str | None) -> str:
    """出题在网关侧的「会话」标识。

    有些 OpenAI 兼容网关（如 opencode zen）按对话要求会话级请求头，缺了直接
    400。标识必须**可复现**：同一批题要落在同一个会话里，网关才可能复用
    上下文/缓存；用随机 uuid 等于每道题开一个新会话，白丢这份复用。

    worker 会传 `quiz-{set_id}`（一张套卡 = 一个会话）；没有套卡上下文时退回
    「quiz-{套卡 id}」，仍是稳定串。
    """
    return session_id or f"quiz-{set_id}"


class QuizGenerationService:
    """题目生成与验证的用例编排。"""

    def __init__(self, session_factory=get_session) -> None:
        self._session = session_factory
        # 文件级知识点的读写走**同一个** session 工厂：测试、定制部署换掉工厂时，
        # 缓存层必须跟着换。用模块级单例会让测试连到全局引擎（连接绑在别的
        # event loop 上，报 "another operation is in progress"），那不是测试的毛病。
        #
        # import 放在这里而不是模块顶部：`file_points_service` 在**调用时**才反过来
        # 用本模块的 prompt 与 `_ask_json`，所以这里 import 不构成环。
        from services.file_points_service import FilePointsService

        from services.file_points_service import STATUS_OK as FILE_POINTS_OK

        self._file_points = FilePointsService(session_factory=session_factory)
        # 试卷切题：只用来「出题兜底时补切」与读布局（懒切限量在服务自己里）
        self._exam_split = ExamSplitService(session_factory=session_factory)
        # 闭集分类：按题出题前把「这卷的题」对齐「这本笔记本的点」（P2 §5）
        from services.exam_classify_service import ExamClassifyService

        self._exam_classify = ExamClassifyService(session_factory=session_factory)
        # `ensure_file_points` 的「可用」只有一个读法（`status == "ok"`）。存成实例
        # 属性而不是每次拿字符串比：这个字符串在服务层是常量，在这条链路上出现两次
        # 以上，抄错一次就是「永远拿不到清单」的静默降级。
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
    # 2.5 按节 / 按页取单元（Q1 的选题单位）
    # ------------------------------------------------------------------

    async def list_sections(self, *, file_ids: list[str]) -> list[dict]:
        """一条只读 SQL 拿到这批资料的「节」清单（§2.1）。

        返回 0 行 = 这批资料没有节 → 调用方退回现状路径（一条语句都不改）。

        三个刻意的选择：

        - **不过滤 `embedding`**：节是结构，与有没有向量无关。加了那个条件，一份正在
          回填向量的文件会「少几节能出题」，而用户看不到原因。
        - **SQL 里按 `(file_id, section_idx)` 排，Python 再按 `file_ids` 的给定顺序重排**：
          不按 file_id 字典序，否则用户勾选顺序被打乱，题目的文件归属就与选择无关了。
        - **只看 `section_idx`，不看 `structure_source`**：后者只用于诊断与展示
          （`docs/interface-chunks-to-quiz.md` §1.1 第 3 条）。
        """
        if not file_ids:
            return []
        sql = """
            SELECT c.file_id::text           AS file_id,
                   c.section_idx             AS section_idx,
                   MIN(c.heading_path)       AS heading_path,
                   COUNT(*)                  AS chunk_count,
                   SUM(char_length(c.content)) AS char_total,
                   MIN(c.chunk_index)        AS first_index
              FROM chunks c
             WHERE c.file_id = ANY(CAST(:file_ids AS uuid[]))
               AND c.section_idx IS NOT NULL
             GROUP BY c.file_id, c.section_idx
             ORDER BY c.file_id, c.section_idx
        """
        async with self._session() as session:
            rows = (
                await session.execute(text(sql), {"file_ids": list(file_ids)})
            ).mappings().all()
        units = [dict(row) for row in rows]
        order = {str(file_id): index for index, file_id in enumerate(file_ids)}
        # 用户勾选顺序优先：同一份资料内部的节仍按文档序
        units.sort(key=lambda unit: (order.get(unit["file_id"], 0), unit["section_idx"]))
        return units

    async def sample_section_chunks(self, units: list[dict]) -> list[dict]:
        """逐节取证据：每节的首段 + 中间段（`EVIDENCE_PER_SECTION`）。

        展示层要的是「这一节讲了什么」，所以取的是**同一节里**的头两处，而不是全库抽样。
        节内只有 1 段时就是那 1 段。

        `(file_id, section_idx)` 用 `VALUES` 连接而不是两个 `ANY`：后者会取到
        「文件 A 的第 3 节 + 文件 B 的第 3 节」这种交叉配对，凭空多出别的文件的证据。
        """
        if not units:
            return []
        values = []
        params: dict = {}
        for index, unit in enumerate(units):
            values.append(
                f"(CAST(:file_{index} AS uuid), CAST(:section_{index} AS integer))"
            )
            params[f"file_{index}"] = str(unit["file_id"])
            params[f"section_{index}"] = int(unit["section_idx"])
        sql = f"""
            WITH selected AS (
                SELECT * FROM (VALUES {", ".join(values)})
                    AS picked(file_id, section_idx)
            ),
            numbered AS (
                SELECT c.id AS chunk_id,
                       c.file_id,
                       c.section_idx,
                       c.heading_path,
                       c.page_number,
                       c.chunk_index,
                       c.content,
                       COALESCE(nf.display_name, f.original_filename) AS doc_title,
                       ROW_NUMBER() OVER (
                           PARTITION BY c.file_id, c.section_idx
                           ORDER BY c.chunk_index
                       ) AS rn,
                       COUNT(*) OVER (
                           PARTITION BY c.file_id, c.section_idx
                       ) AS total
                  FROM chunks c
                  JOIN selected s
                    ON s.file_id = c.file_id AND s.section_idx = c.section_idx
                  JOIN files f ON f.id = c.file_id
                  JOIN notebook_files nf ON nf.file_id = c.file_id
             )
            SELECT chunk_id, file_id, section_idx, heading_path, page_number,
                   chunk_index, content, doc_title
              FROM numbered
             WHERE rn = 1 OR rn = GREATEST(2, (total + 1) / 2)
             ORDER BY file_id, section_idx, chunk_index
        """
        async with self._session() as session:
            rows = (
                await session.execute(text(sql), params)
            ).mappings().all()
        return [dict(row) for row in rows]

    async def sample_exam_pages(
        self, *, notebook_id: str, user_id: str, file_ids: list[str]
    ) -> list[dict]:
        """试卷的「单元」是**页**（§4.2）：一页一行，取原文当证据。

        `f.category = 'exam'` 写死在 SQL 里、不从参数来：漏了它就会把课件块当试卷页，
        而参数是调用方传的，写死是唯一不靠自觉的写法。

        不向量化、不检索：出题**没有 query**，要的是「每一页都覆盖到」，而检索会把
        相似页挤在一起，与配额的「分散」正好相反。
        """
        if not file_ids:
            return []
        sql = """
            SELECT DISTINCT ON (c.file_id, c.page_number)
                   c.id                    AS chunk_id,
                   c.file_id               AS file_id,
                   c.page_number           AS page_number,
                   c.chunk_index           AS chunk_index,
                   c.content               AS content,
                   COALESCE(nf.display_name, f.original_filename) AS doc_title
              FROM chunks c
              JOIN files f ON f.id = c.file_id
              JOIN notebook_files nf
                ON nf.file_id = c.file_id AND nf.notebook_id = :notebook_id
              JOIN notebooks n ON n.id = nf.notebook_id AND n.user_id = :user_id
             WHERE nf.is_enabled
               AND f.user_id = :user_id
               AND f.category = 'exam'
               AND c.file_id = ANY(CAST(:file_ids AS uuid[]))
             ORDER BY c.file_id, c.page_number NULLS FIRST, c.chunk_index
        """
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(sql),
                    {
                        "notebook_id": uuid.UUID(str(notebook_id)),
                        "user_id": user_id,
                        "file_ids": list(file_ids),
                    },
                )
            ).mappings().all()
        order = {str(file_id): index for index, file_id in enumerate(file_ids)}
        chunks = [dict(row) for row in rows]
        chunks.sort(
            key=lambda chunk: (
                order.get(str(chunk["file_id"]), 0),
                (chunk["page_number"] is None, chunk["page_number"] or 0),
            )
        )
        return chunks

    async def _section_usage(self, set_id: str) -> dict[tuple[str, int | None], int]:
        """这张套卡在每个单元（节 / 页）上**已经**出了几题（§2.2 的 `_section_usage`）。

        补缺额时要接着上次排：到达 `MAX_QUIZZES_PER_SECTION` 的节不再入选，只出过 1 题
        的节仍有资格。没有这一步，第二次跑又把前 N 节填满，后面的节永远没题。

        试卷的知识点 `section_idx` 是 NULL，这里**顺手按页**也数一份：否则试卷补缺额
        时一张纸都算「没用过」，同一页会反复出题。
        """
        try:
            sid = uuid.UUID(str(set_id))
        except (ValueError, AttributeError, TypeError):
            return {}
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT kp.file_id::text AS file_id,
                               kp.section_idx    AS section_idx,
                               kp.page           AS page,
                               COUNT(*)          AS used
                          FROM quizzes q
                          JOIN quiz_set_knowledge_points kp
                            ON kp.id = q.knowledge_point_id
                         WHERE q.set_id = :set_id
                         GROUP BY kp.file_id, kp.section_idx, kp.page
                        """
                    ),
                    {"set_id": sid},
                )
            ).mappings().all()
        usage: dict[tuple[str, int | None], int] = {}
        for row in rows:
            key = _unit_key(
                {
                    "file_id": row["file_id"],
                    "section_idx": row["section_idx"],
                    "page_number": row["page"],
                }
            )
            usage[key] = usage.get(key, 0) + int(row["used"])
        return usage

    async def _weak_sections(
        self, *, notebook_id: str, user_id: str, file_ids: list[str]
    ) -> dict[tuple[str, int], dict]:
        """这本笔记里「用户哪几节错得多」（§7.1）：一条 SQL，**不建表**。

        口径三条，缺一条就会把错的数据当成薄弱：

        - 每题只算**最后一次尝试**（`DISTINCT ON (quiz_id)`）：否则「先错后对」会被算成
          一次错误，而这正是用户重做一次就想修掉的东西。
        - 限本笔记本 + 本用户：跨笔记本的同一节课内容不同（`files` 按 sha256 去重，但节
          边界跟切法走），跨用户没有意义。
        - 只统计**本次勾选的文件**：否则会拿另一门课的错误率来排这节课的节。
        - 只算**已判**的行（`judge_status = 'done'`，024）：异步判卷的作答在判完之前
          没有对错，算进来会让「没判」被当成「答错」，把错题复习引到没做错的节上。

        为什么不建 `section_mastery` 表：项目规矩是「能推导的不落列」。这张聚合一屏能看
        完（题数上限 50/套），现算来得及；建表就要处理「做题时更新」「删卡时回滚」「历史
        口径变化」三件事，全是新 bug 面。

        返回 `{(file_id, section_idx): {"attempted", "wrong", "heading_path"}}`。样本量
        门槛（`MIN_WEAKNESS_ATTEMPTS`）不在这里判：排序规则与门槛放在同一个纯函数里，
        冷启动与"样本不足"才是同一段代码。
        """
        if not file_ids:
            return {}
        sql = """
            WITH latest AS (
                SELECT DISTINCT ON (h.quiz_id) h.quiz_id, h.is_correct
                  FROM user_quiz_history h
                 WHERE h.user_id = :user_id
                   AND h.notebook_id = :notebook_id
                   AND h.judge_status = 'done'
                 ORDER BY h.quiz_id, h.created_at DESC, h.attempt_number DESC
            )
            SELECT kp.file_id::text                AS file_id,
                   kp.section_idx                  AS section_idx,
                   MAX(kp.chapter)                 AS heading_path,
                   COUNT(*)                        AS attempted,
                   COUNT(*) FILTER (WHERE NOT l.is_correct) AS wrong
              FROM latest l
              JOIN quizzes q ON q.id = l.quiz_id
              JOIN quiz_set_knowledge_points kp ON kp.id = q.knowledge_point_id
             WHERE kp.section_idx IS NOT NULL
               AND kp.file_id = ANY(CAST(:file_ids AS uuid[]))
             GROUP BY kp.file_id, kp.section_idx
        """
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(sql),
                    {
                        "user_id": user_id,
                        "notebook_id": uuid.UUID(str(notebook_id)),
                        "file_ids": list(file_ids),
                    },
                )
            ).mappings().all()
        stats = {
            (row["file_id"], int(row["section_idx"])): {
                "attempted": int(row["attempted"]),
                "wrong": int(row["wrong"]),
                "heading_path": row["heading_path"],
            }
            for row in rows
        }
        # 只把「够格算薄弱」的节交出去：调用方拿到的这份名单就是它要用的那一份，
        # 不需要再记一次 MIN_WEAKNESS_ATTEMPTS（判定见 `_qualifies_as_weak`）
        return {key: info for key, info in stats.items() if _qualifies_as_weak(info)}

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
        source: str = "material",
        deadline_at: float | None = None,
    ) -> dict:
        """一套卡开跑前的资料上下文：选题单位 → 知识点 → 出题计划。

        **第一步永远是「文件级清单」**（Q2）：对选中文件并行走
        `file_points_service.ensure_file_points`，**拿到清单的**先复制进
        `quiz_set_knowledge_points`，之后三条路径一行都不用改——它们都从
        `_load_points(set_id)` 读，读到的就是缓存来的点（0 次模型调用）。拿不到的
        文件保持原样，三条路径自然退回按套抽样提炼（今天的行为）。

        为什么靠「预先把点写进套卡表」而不是给三条路径各加一个分支：分支要加三处，
        每处都要重新回答「缺哪几个单元、该不该提炼」，而这条判断已经写在
        `_prepare_from_units` 的 `missing` 与 `_prepare_from_samples` 的 `not points`
        里了。预写一次，两处判断都对。

        两条路，**按有没有「节」分**（§2.3 / §2.4）：

        - 有节（`list_sections` 非空）：先选节、再只对入选的节提炼知识点。顺序反过来
          之后，提炼输入的大小随**题数**走（5–10 段），不随节数走（可能 50+），prompt
          不会爆。
        - 没有节：退回改造前的「抽样 → 提炼 → 轮流分配」，一条语句都不改（终态路径，
          不是临时兼容：PDF 在 S3 之前全是 NULL）。
        - `source=past_exam`：单元是**页**（§4.2），配额与结构路径共用同一个函数。

        知识点提炼失败（模型把预算全花在思考上、回不了 JSON、或一个概念都没提炼
        出来）**不抛异常**：降级成「按片段直接出题」，题目没有知识点指向，用户至少
        能拿到题 —— 一张卡出 0 道是最差的结果。

        Args:
            deadline_at: 这一步的**绝对**预算终点（`time.monotonic()` 口径）。由
                worker 按「这一轮还剩多少」算好传进来；不传就在这一步现算一份等长的
                （见 `_SOURCES_BUDGET_S`），直接调用方（测试、脚本）因此也拿到同样的
                上界，不会变成「无预算」。

        Returns:
            `{"sources": [{knowledge_point|None, evidence}, ...], "note": str|None}`。
            `sources` 第 i 项就是第 i 道题的出题依据，长度可能小于 `count`
            （知识点不够时按 §8 少出题，不硬造）；`note` 是降级说明，没有降级就是 None
        """
        budget = (
            deadline_at if deadline_at is not None else time.monotonic() + _SOURCES_BUDGET_S
        )
        await self._seed_file_points(
            set_id=set_id,
            notebook_id=notebook_id,
            file_ids=file_ids,
            deadline_at=budget,
            source=source,
        )

        if source == "past_exam":
            return await self._prepare_from_exams(
                set_id=set_id,
                notebook_id=notebook_id,
                user_id=user_id,
                file_ids=file_ids,
                count=count,
                topic=topic,
                source=source,
                deadline_at=budget,
            )
        else:
            sections = await self.list_sections(file_ids=file_ids)
            if sections:
                return await self._prepare_from_units(
                    set_id=set_id,
                    notebook_id=notebook_id,
                    user_id=user_id,
                    file_ids=file_ids,
                    units=sections,
                    count=count,
                    topic=topic,
                    mode="section",
                    source=source,
                )
        return await self._prepare_from_samples(
            set_id=set_id,
            notebook_id=notebook_id,
            user_id=user_id,
            file_ids=file_ids,
            count=count,
            topic=topic,
            mode="material",
        )

    # ------------------------------------------------------------------
    # 试卷：按题 / 按页两条路径，各出 sources 再拼（P2 §6.1）
    # ------------------------------------------------------------------

    async def _prepare_from_exams(
        self,
        *,
        set_id: str,
        notebook_id: str,
        user_id: str,
        file_ids: list[str],
        count: int,
        topic: str | None,
        source: str,
        deadline_at: float,
    ) -> dict:
        """试卷出题：先补切未切的卷，再**按文件**分派到题目路径 / 页路径。

        为什么要分派而不是全走一条路：切得出题的卷应该按题出（引用是「第 3 题」），
        切不动的卷只能按页（引用退到页码）。同一套题里两份卷可能各走一条路，所以两边
        各出一份 sources，按可用单元数的比例分配名额，拼起来截到 `count`。

        名额的算法有一处有意的不对称：题目路径没填满的名额**回流**给页路径。比例只是
        起点，最终要的是「凑够 count 道」，而回流不会让任何一边超配。
        """
        # ① 懒切：每次最多 2 份未切的卷，用剩余预算的一半（§4.1）
        await self._exam_split.ensure_split_for_quiz(
            file_ids=file_ids, deadline_at=deadline_at
        )
        layouts = await self._exam_layouts(file_ids)
        by_question = [
            file_id
            for file_id in file_ids
            if layouts.get(str(file_id)) == EXAM_LAYOUT_BY_QUESTION
        ]
        by_page = [file_id for file_id in file_ids if file_id not in by_question]

        sources: list[dict] = []
        notes: list[str] = []

        page_units: list[dict] = []
        if by_page:
            page_units = await self._exam_units(
                notebook_id=notebook_id, user_id=user_id, file_ids=by_page
            )

        if by_question:
            # ② 闭集分类（P2 §5）：这道题考的是这本笔记本里的哪个**已有点**。放在这里
            # 是唯一知道「哪些卷按题出」的地方；两个指纹都一致时它零调用返回
            await self._exam_classify.ensure_classified(
                notebook_id=notebook_id,
                file_ids=by_question,
                deadline_at=deadline_at,
            )
            count_q = await self._question_share(
                by_question, page_units=len(page_units), count=count
            )
            prepared = await self._prepare_from_questions(
                set_id=set_id,
                notebook_id=notebook_id,
                file_ids=by_question,
                count=count_q,
            )
            sources.extend(prepared["sources"])
            if prepared.get("note"):
                notes.append(prepared["note"])

        if by_question and not sources:
            # 按题路径一道也出不来（笔记本里没有可对上的点、或对上的题都出过了）：
            # 把这批卷**当页用**，再走一遍页路径（施工单 §6.5 的兜底）。这是
            # 「按题产不出东西」的兜底，不是 `by_page` 文件的处理——那条路在上面
            # 已经算好了自己的 `page_units`；这里把全部文件重算一遍，页路径拿到的
            # 就是「所有勾选的卷」，两份卷混选时也不会漏掉任何一份的页。
            by_page = list(file_ids)
            page_units = await self._exam_units(
                notebook_id=notebook_id, user_id=user_id, file_ids=by_page
            )

        if page_units:
            # 题目路径没填满的名额回流给页路径（每边至少 1 由上面的分配保证）
            count_p = max(count - len(sources), 0)
            if count_p:
                prepared = await self._prepare_from_units(
                    set_id=set_id,
                    notebook_id=notebook_id,
                    user_id=user_id,
                    file_ids=by_page,
                    units=page_units,
                    count=count_p,
                    topic=topic,
                    mode="exam",
                    source=source,
                )
                sources.extend(prepared["sources"])
                if prepared.get("note"):
                    notes.append(prepared["note"])

        if not sources:
            # 两边都没出到东西：说不出「为什么」就是一句最差的结果
            notes.append("这份试卷既切不出题、也没有可出题的页")

        return {
            "sources": sources[:count],
            "note": "；".join(dict.fromkeys(notes)) or None,
        }

    async def _question_share(
        self, file_ids: list[str], *, page_units: int, count: int
    ) -> int:
        """题目路径分几道：按两边可用单元数比例，每边至少 1（§6.1）。

        可用单元数在题目侧是「这卷有多少道题」——比「有多少个有证据的点」更稳：
        分类还没跑的时候那个数是 0，会让「按题出题」永远拿不到名额。
        """
        if count <= 1 or page_units <= 0:
            return count
        questions = await self._question_count(file_ids)
        if questions <= 0:
            return 1
        share = round(count * questions / (questions + page_units))
        # 每边至少 1，且不能把另一边的名额吃光
        return min(max(share, 1), count - 1)

    async def _question_count(self, file_ids: list[str]) -> int:
        if not file_ids:
            return 0
        async with self._session() as session:
            return int(
                (
                    await session.execute(
                        text(
                            "SELECT count(*) FROM exam_questions "
                            "WHERE file_id = ANY(CAST(:file_ids AS uuid[]))"
                        ),
                        {"file_ids": list(file_ids)},
                    )
                ).scalar()
                or 0
            )

    async def _exam_layouts(self, file_ids: list[str]) -> dict[str, str | None]:
        """这批文件的切题布局（不在库里的文件不会出现在结果里）。"""
        if not file_ids:
            return {}
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT id::text AS file_id, exam_layout FROM files "
                        "WHERE id = ANY(CAST(:file_ids AS uuid[]))"
                    ),
                    {"file_ids": list(file_ids)},
                )
            ).mappings().all()
        return {row["file_id"]: row["exam_layout"] for row in rows}

    async def _seed_file_points(
        self,
        *,
        set_id: str,
        notebook_id: str,
        file_ids: list[str],
        deadline_at: float,
        source: str,
    ) -> None:
        """把选中文件的**笔记本级清单**复制进这张套卡的知识点表（P1 §3.3）。

        四件事按顺序：

        1. 对每份文件并行 `ensure_file_points(file, notebook)`，**全局**信号量封顶
           `EXTRACT_CONCURRENCY`（`gather(return_exceptions=True)`：一份文件超时只
           影响它自己）
        2. 状态不是 `ok` 的跳过（`empty` / `no_text_layer` / `failed` / `gave_up`
           都说「这份资料拿不到清单」，下游自然退回按套抽样）
        3. 拿到清单的，**按 `contributions` 逐条**复制：一个 (点, 文件) 一行
        4. 过滤掉这张套卡里已经有的（补缺额重跑时 `_load_points` 非空），
           一次 `_save_points` 批量写进 `quiz_set_knowledge_points`

        为什么第 3 步是「一个 (点, 文件) 一行」，而不是「一个点一行」：一个概念可能
        同时出现在两份课件里。若只落一行，那个点只会挂到某一份文件与它的一节上，
        另一份文件的节会被下游 `_prepare_from_units` 的 `missing` 判成「没提炼过」，
        于是重复提炼或退回抽样——而它明明已经提炼过了。

        为什么只对 `source="material"` 做：试卷的单元是**页**，它的知识点语义是
        「这一页考的是什么」（`mode="exam"` 那条 prompt），而文件级清单按批提炼、会把
        页语义压平；Q1 的 E1/E2 钉的就是页级考点。试卷照旧走按页抽样提炼。

        「拿不到」的四种情况都只记一条 `file_points_unavailable` 并原样放过——
        下游自然退回按套抽样，本套题照出。**不在这里降级出题**：那会把「哪几个单元
        缺知识点」这份判断复制到这里，与 `_prepare_from_units` 的 `missing` 打架。
        """
        if source != "material" or not file_ids:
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
        # 已经复制过的不再复制（补缺额重跑会再走一次这里）。键里带 `section_idx`：
        # 同一份文件里「React」（第 3 节）与「ReAct」（第 5 节）是两个概念，按归一化
        # 名去重会把后一个挤掉；跨文件也一律不去重，各文件的点都进套卡表。
        # 真出了两道考察同一概念的题，由现有的「题干归一化查重」兜底（会重问一次）。
        have = {
            (str(point["file_id"]), point["section_idx"], point["point"])
            for point in existing
        }

        collected: list[dict] = []
        for file_id, result in zip(file_ids, results):
            if isinstance(result, BaseException):
                # 一份文件炸掉不该带走整套：只它自己退回抽样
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

    async def _prepare_from_units(
        self,
        *,
        set_id: str,
        notebook_id: str,
        user_id: str,
        file_ids: list[str],
        units: list[dict],
        count: int,
        topic: str | None,
        mode: str,
        source: str,
    ) -> dict:
        """按节（或按页）出题：配额 → 只取入选单元的证据 → 只补缺的知识点 → 排题。

        薄弱节只在**节**这条路上参与（`mode == "section"`）：试卷的页级薄弱点留给 Q3，
        而拿 `page` 偷偷当 `section_idx` 是两个语义（§7.5）。
        """
        used_sections = await self._section_usage(set_id)
        weak_sections: dict[tuple[str, int], dict] = {}
        if mode == "section":
            weak_sections = await self._weak_sections(
                notebook_id=notebook_id, user_id=user_id, file_ids=file_ids
            )
        quotas = _plan_section_quotas(units, count, used_sections, weak_sections)
        if not quotas:
            logger.warning(
                "quiz_sections_exhausted", set_id=str(set_id), units=len(units)
            )
            return {"sources": [], "note": "这一套的节都已经出满题了"}

        logger.info(
            "quiz_sections_planned",
            set_id=str(set_id),
            requested=count,
            sections=[list(_unit_key(unit)) for unit in quotas],
            quotas={str(list(_unit_key(unit))): unit["quota"] for unit in quotas},
        )

        # 证据只取入选单元的：整份资料的片段全塞进来，prompt 会爆，也与「这几节」无关
        if mode == "exam":
            chunks = [
                dict(unit) for unit in units if _unit_key(unit) in {_unit_key(u) for u in quotas}
            ]
        else:
            chunks = await self.sample_section_chunks(quotas)
        if not chunks:
            raise ValidationError("勾选的资料里没有可用的片段（可能还没切块）")

        points = await self._load_points(set_id)
        have = {_point_band(point) for point in points}
        missing = [unit for unit in quotas if _unit_key(unit) not in have]
        if missing:
            excerpt_chunks = [
                chunk for chunk in chunks if _unit_key(chunk) in {_unit_key(unit) for unit in missing}
            ]
            extracted: list[dict] = []
            if excerpt_chunks:
                # 上下文只喂给提炼（决定优先覆盖哪个知识点），不进题目 prompt（§3.4）
                context = await self.session_context(notebook_id)
                try:
                    extracted = await self._extract_knowledge_points(
                        chunks=excerpt_chunks,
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
            if extracted:
                points = points + await self._save_points(set_id, extracted)
            else:
                # 提炼失败 / 这一批片段读不出概念：按单元的证据直接出题，不空手而归
                logger.warning(
                    "quiz_knowledge_points_degraded",
                    set_id=str(set_id),
                    chunks=len(excerpt_chunks or chunks),
                )
                sources = []
                for unit in quotas:
                    own = [
                        chunk for chunk in chunks if _unit_key(chunk) == _unit_key(unit)
                    ]
                    for _ in range(int(unit["quota"])):
                        if own:
                            sources.append({"knowledge_point": None, "evidence": own})
                return {"sources": sources, "note": "知识点提炼失败，已降级"}

        used_points = await self._point_usage(set_id)
        plan = _plan_quizzes_by_section(points, quotas, used_points)
        if len(plan) < count:
            logger.warning(
                "quiz_sources_shortfall",
                set_id=str(set_id),
                points=len(points),
                planned=len(plan),
                requested=count,
                sections=len(quotas),
            )
        return {
            "sources": [
                {"knowledge_point": point, "evidence": _support_evidence(point, chunks)}
                for point in plan
            ],
            "note": None,
        }

    # ------------------------------------------------------------------
    # 2.6 按题出题（P2 §6.2）：卷子切得出题时走这条，不再按页提炼考点
    # ------------------------------------------------------------------

    async def _prepare_from_questions(
        self,
        *,
        set_id: str,
        notebook_id: str,
        file_ids: list[str],
        count: int,
    ) -> dict:
        """按题出题：把笔记本里的点搬进套卡，筛「有试卷证据」的点，一点一题。

        与按页那条路的区别不只是粒度：**这条路不提炼任何知识点、不调模型**（除了后面
        真正的出题调用）。试卷不再自己造点——它对齐的是课件提炼出来的那一套（§0）。

        Returns:
            `{"sources": [...], "note": ...}`，每个 source 除知识点与证据外还带
            `exam_question_id` / `source_question_label`（要一路传到 quizzes 行上）。
        """
        await self._seed_points_from_material(
            set_id=set_id, notebook_id=notebook_id
        )
        points = await self._load_points(set_id)
        by_point = await self._questions_by_point(
            notebook_id=notebook_id, file_ids=file_ids
        )
        # ④ 规划内去重**必须用内存集合**：整个计划在 prepare 里一次算完，`quizzes` 行是
        # 之后一道一道插的，规划期内 `NOT EXISTS (SELECT 1 FROM quizzes …)` 永远为真，
        # 同一道题会被出两次（§6.2）
        seen = await self._used_exam_questions(set_id)

        matched = [
            point
            for point in points
            if str(point.get("point_id") or "") in by_point
        ]
        # 「这个点有题」不够，还要「这个点还有**没用过**的题」。共用题（一道题挂几个
        # 点，真链路里 FIRST/FOLLOW 就共享第 2 题）会让某个点的题全被出过、`used`
        # 却仍是 0，于是 `_plan_quiz_sources` 把名额给它，循环里 `if not candidates:
        # continue` 跳过又**不回填** —— 名额就这么空转（真链路：`{"planned": 0,
        # "requested": 1, "points": 7}`，而库里还有 3 道没用过的题）。
        eligible = [
            point
            for point in matched
            if any(
                question["id"] not in seen
                for question in by_point[str(point["point_id"])]
            )
        ]
        # 「对上了几道题」：证据行是这件事的唯一来源（`exam_classifications` 的
        # `classified_count` 数的是同一批行），④ 的文案要用它，不能用本轮出了几道
        matched_ids = {
            question["id"]
            for point in matched
            for question in by_point[str(point["point_id"])]
        }
        if not eligible:
            if matched:
                # 对上了、但每一道都已经被这套出过：名额给谁都是空转
                logger.warning(
                    "quiz_exam_questions_exhausted",
                    set_id=str(set_id),
                    files=len(file_ids),
                    points=len(matched),
                    questions=len(matched_ids),
                )
                return {
                    "sources": [],
                    "note": f"试卷里对上的 {len(matched_ids)} 道题都已经出过了",
                }
            logger.warning(
                "quiz_exam_questions_unclassified",
                set_id=str(set_id),
                files=len(file_ids),
                points=len(points),
            )
            return {"sources": [], "note": "试卷的题还没对上笔记本里的知识点"}

        used = await self._point_usage(set_id)
        plan = _plan_quiz_sources(eligible, used, count)

        sources: list[dict] = []
        for point in plan:
            candidates = [
                question
                for question in by_point.get(str(point.get("point_id") or ""), [])
                if question["id"] not in seen
            ]
            if not candidates:
                continue
            question = candidates[0]
            seen.add(question["id"])
            sources.append(
                {
                    "knowledge_point": point,
                    "evidence": [
                        {
                            "content": question["stem"],
                            "page_number": question["page_from"],
                            "file_id": question["file_id"],
                            "doc_title": question["doc_title"],
                            "chunk_id": None,
                            "question_label": question["label"],
                        }
                    ],
                    "exam_question_id": question["id"],
                    "source_question_label": question["label"],
                }
            )

        note = None
        if len(sources) < count:
            # 数字必须是**真实的分类结果**，不是本轮出了几道：拿后者冒充「对上了几道」
            # 会写出一句与库相反的话（真链路：文案说「只有 0 道题对上」，而同一时刻
            # `exam_classifications.classified_count=5`、套卡里已有 2 道带引用的题）。
            total = await self._question_count(file_ids)
            note = (
                f"试卷 {total} 道题里 {len(matched_ids)} 道对上了知识点"
                f"（每个知识点最多 {MAX_QUIZZES_PER_POINT} 题），本次只出 "
                f"{len(sources)} 道"
            )
            logger.warning(
                "quiz_exam_questions_shortfall",
                set_id=str(set_id),
                planned=len(sources),
                requested=count,
                points=len(eligible),
                classified=len(matched_ids),
                questions=total,
            )
        return {"sources": sources, "note": note}

    async def _seed_points_from_material(
        self, *, set_id: str, notebook_id: str
    ) -> int:
        """把笔记本级知识点**只读**搬进这张套卡的知识点表（P2 §6.4）。

        为什么是「搬运」而不是放开 `_seed_file_points` 的 `source != "material"` 早退：
        `ensure_file_points` 不看 category，放开后每份试卷会被按批提炼、写进**同一个**
        笔记本池子——「试卷不造点」当场破，而且用卷子自己提炼的点给卷子的题分类，是
        自己解释自己。

        三条 SQL 细节都不能省：

        - `ORDER BY p.id, c.chunk_index, c.id`：不然「取哪一行证据」是实现相关的，
          每次跑可能挑到不同证据行，`page` / `section_idx` 就漂
        - `chapter` 兜底 `未标注`：`quiz_set_knowledge_points.chapter` 是 NOT NULL，
          无结构 PDF 的 `heading_path` 是 NULL，不兜底写套卡直接 500
        - `f.category <> 'exam'` + `JOIN chunks`（INNER）：题目证据行的 `chunk_id` 是空，
          两个条件各挡一层，同时把「卷子自己的证据」排除在外

        Returns:
            这次新搬进来几行（已经有的一行不动）。
        """
        existing = {
            str(point["point_id"])
            for point in await self._load_points(set_id)
            if point.get("point_id")
        }
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT DISTINCT ON (p.id)
                               p.id   AS point_id,
                               p.name AS point,
                               c.file_id,
                               c.page_number,
                               c.section_idx,
                               COALESCE(NULLIF(btrim(c.heading_path), ''), '未标注')
                                      AS heading_path
                          FROM notebook_knowledge_points p
                          JOIN knowledge_point_evidence e ON e.point_id = p.id
                          JOIN chunks c ON c.id = e.chunk_id
                          JOIN files f ON f.id = c.file_id AND f.category <> 'exam'
                         WHERE p.notebook_id = :notebook_id
                         ORDER BY p.id, c.chunk_index, c.id
                        """
                    ),
                    {"notebook_id": uuid.UUID(str(notebook_id))},
                )
            ).mappings().all()

        fresh = [
            {
                "file_id": str(row["file_id"]),
                "page": row["page_number"],
                "chapter": row["heading_path"],
                "point": row["point"],
                "section_idx": row["section_idx"],
                "point_id": str(row["point_id"]),
            }
            for row in rows
            if str(row["point_id"]) not in existing
        ]
        if not fresh:
            return 0
        await self._save_points(set_id, fresh)
        logger.info(
            "quiz_exam_points_copied", set_id=str(set_id), points=len(fresh)
        )
        return len(fresh)

    async def _questions_by_point(
        self, *, notebook_id: str, file_ids: list[str]
    ) -> dict[str, list[dict]]:
        """这批卷的题按「笔记本级知识点」分组（分类的结果就是这个映射）。

        一道题可以挂多个点（§5.2 的 points 是数组），所以这里按 (题, 点) 展开再分组：
        同一个点下面每道题只出现一次，题与点的对应关系由 `knowledge_point_evidence`
        唯一决定。
        """
        if not file_ids:
            return {}
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT q.id::text          AS id,
                               q.file_id::text     AS file_id,
                               q.number            AS number,
                               q.sub_number        AS sub_number,
                               q.stem              AS stem,
                               q.page_from         AS page_from,
                               e.point_id::text    AS point_id,
                               COALESCE(nf.display_name, f.original_filename)
                                                   AS doc_title
                          FROM exam_questions q
                          JOIN files f ON f.id = q.file_id
                          LEFT JOIN notebook_files nf
                            ON nf.file_id = q.file_id
                           AND nf.notebook_id = :notebook_id
                          JOIN knowledge_point_evidence e ON e.exam_question_id = q.id
                         WHERE q.file_id = ANY(CAST(:file_ids AS uuid[]))
                         ORDER BY q.file_id, q.number, q.sub_number
                        """
                    ),
                    {
                        "notebook_id": uuid.UUID(str(notebook_id)),
                        "file_ids": list(file_ids),
                    },
                )
            ).mappings().all()

        grouped: dict[str, list[dict]] = {}
        seen: set[tuple[str, str]] = set()
        for row in rows:
            key = (row["point_id"], row["id"])
            if key in seen:
                continue
            seen.add(key)
            grouped.setdefault(row["point_id"], []).append(
                {
                    "id": row["id"],
                    "file_id": row["file_id"],
                    "number": row["number"],
                    "sub_number": row["sub_number"],
                    "stem": row["stem"],
                    "page_from": row["page_from"],
                    "doc_title": row["doc_title"],
                    "label": question_label(row["number"], row["sub_number"]),
                }
            )
        return grouped

    async def _used_exam_questions(self, set_id: str) -> set[str]:
        """这套卡已经用过哪些题（补缺额时不能再出同一道）。

        只在**进入规划之前**读一次：规划是内存里的计划，`quizzes` 行是之后才插的，
        所以循环里再查库拿不到规划内刚选过的题（§6.2 ④）。
        """
        try:
            sid = uuid.UUID(str(set_id))
        except (ValueError, AttributeError, TypeError):
            return set()
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT exam_question_id::text AS question_id FROM quizzes "
                        "WHERE set_id = :set_id AND exam_question_id IS NOT NULL"
                    ),
                    {"set_id": sid},
                )
            ).scalars().all()
        return {row for row in rows if row}

    async def _exam_units(
        self, *, notebook_id: str, user_id: str, file_ids: list[str]
    ) -> list[dict]:
        """试卷页 → 单元（`page_number` 为 NULL 时整份当一页，记 0）。"""
        chunks = await self.sample_exam_pages(
            notebook_id=notebook_id, user_id=user_id, file_ids=file_ids
        )
        units: list[dict] = []
        seen: set[tuple[str, int | None]] = set()
        for chunk in chunks:
            key = _unit_key(chunk)
            if key in seen:
                continue
            seen.add(key)
            units.append(
                {
                    "file_id": str(chunk["file_id"]),
                    "page_number": chunk["page_number"],
                    "heading_path": None,
                    "chunk_count": 1,
                    "char_total": len(chunk.get("content") or ""),
                    "first_index": chunk.get("chunk_index"),
                    "chunk_id": chunk["chunk_id"],
                    "content": chunk.get("content"),
                    "doc_title": chunk.get("doc_title"),
                }
            )
        return units

    async def _prepare_from_samples(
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
        """退回路径（没有节）：抽样 → 提炼 → 轮流分配。行为与 Q1 之前逐项相同。"""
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
                    mode=mode,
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
        mode: str = "material",
    ) -> list[dict]:
        """让模型从样本里提炼知识点，并收口成可落库的行（§3.2）。"""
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
            # 模型偶尔回一个数组（只看 {"knowledge_points": [...]} 的内部那层）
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
                        SELECT id, file_id, page, chapter, point, section_idx, point_id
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
                "section_idx": row["section_idx"],
                # 笔记本级那一行（P1 双写的另一半）。按题出题要靠它去查「这道题考的是
                # 哪个点」，老行这里是 None（P2 之前没有这道桥）
                "point_id": str(row["point_id"]) if row["point_id"] else None,
            }
            for row in rows
        ]

    async def _save_points(self, set_id: str, points: list[dict]) -> list[dict]:
        """把提炼结果写进 `quiz_set_knowledge_points`，返回带 id 的行。

        `created_at` 按提炼顺序在微秒上错开：一批行同一刻插入时，`ORDER BY
        created_at, id` 只能靠随机 uuid 决胜负，详情页的知识点顺序就每次刷新都变。
        换成「提炼顺序」既确定又是人读得懂的（按课件讲的顺序讲知识点）。

        **双写**（施工单 §2.4）：行里同时带 `point_id`（笔记本级那个点）和从主证据
        推导出来的老列（`file_id` / `section_idx` / `page` / `chapter`）。老列不是
        冗余的装饰：`_weak_sections` 按 `(file_id, section_idx)` 聚合、`_section_usage`
        按它分组、详情页直接显示它。新行只填 `point_id` 的话，`WHERE section_idx
        IS NOT NULL` 会把所有新行滤掉，薄弱节统计**静默归零**。

        `point_id` 可空：按套抽样提炼出来的点（`source="past_exam"` 与降级路径）
        没有笔记本级那一行，它们只有老列。
        """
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
                        # 标签不是外键：S4 重切之后它可能指向「第 3 节现在是别的内容」，
                        # 但不会崩、不会丢行（§2.6）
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
        topic: str | None = None,
        evidence: list[dict] | None = None,
        session_id: str | None = None,
        max_retries: int = 3,
        knowledge_point: dict | None = None,
        avoid_questions: list[str] | None = None,
        quiz_type: str = "single_choice",
        source: str = "material",
        blocked_question: str | None = None,
        duplicate_retries: int = 1,
        exam_question_id: str | None = None,
        source_question_label: str | None = None,
        *,
        slot: int,
        lease_token: int,
    ) -> dict | None:
        """生成一道题目挂到套卡的第 `slot` 位，失败重试。

        流程：
        1. LLM 生成题目（有知识点/材料时按它们出）
        2. 存进 `quizzes`（`_save_quiz` 自己开短事务）；撞槽时返回 `None`
        3. 任何一步失败就重试，最多 `max_retries` 次；都失败抛异常（worker 记成失败题）

        **难度不在这里**：Q1 把「按档位写 + 另一个模型判档」整条删掉了。调研已证
        LLM 自评难度不可靠，而这一环还要多一次调用、一个 60s 预算、一个绕开
        `get_chat_client` 的独立端点。既然不再用它做判断，留着它就是账单上的一句谎。

        **事务边界**：确认套卡存在、以及每题落库，各自是一个短事务；中间的 LLM
        调用**不持有连接**。改前是一个事务从入口包到 commit，中间夹着三次可能
        长达数分钟的模型调用——池 20 + 溢出 10，点 20 张卡就能把库抽干，连正在流式
        输出的对话都会在 pool_timeout 之后 500。

        `slot` / `lease_token` 必填（裁决 3）：产物行写入要带「我还持有这张卡的租约」
        与「写第几位」两个条件，漏传就是数据缺陷而不是报错，所以不给默认值。

        Args:
            set_id: 题目归属的套卡。套卡必须在库里（worker 抢到 running 才会有）
            topic: 题目主题（可选，用于 LLM 生成提示）
            evidence: 出题依据的材料片段（形状见 _evidence_items）。None 表示凭常识
                出题，与改造前行为一致
            session_id: 提供给网关的会话标识；None 时按套卡推导一个稳定串
                （见 _quiz_session_id）。端点不需要该头时 ChatClient 会忽略它
            max_retries: 最多尝试几次，默认 3
            knowledge_point: 这道题要考的知识点（§4 一题一点）；None 表示不限定
            avoid_questions: 这套里已经出过的题干，prompt 里用来防重复
            blocked_question: 上一版撞了重复的那道题干（重问时作为「换考法」的靶子）
            duplicate_retries: 撞重复后还能重问几次（默认 1：只重问一次）
            exam_question_id: 这道题出自试卷的哪一道题（P2 §6.3）。按页出题与课件出题
                都不传它，NULL 就是「不是按题出的」
            source_question_label: 写时抄下的「第 3 题（第 2 问）」。与 `exam_question_id`
                必须一起给：指针会被 `ON DELETE SET NULL` 清掉，标签不会
            slot: 这道题写进套卡的哪一位（`0 … requested_count-1`）
            lease_token: 这次认领的令牌；写入被它挡住说明卡已经不归我了

        Returns:
            {
                "id": str,
                "set_id": str,
                "slot": int,
                "question": str,
                "correct_answer": str,
                "options": list or None
            }
            或 `None`——这个位置已经被别人占了（预期结果，不是失败）。

        Raises:
            NotFoundException: 套卡不存在（含生成途中被删；不重试，重试也没有意义）
            LeaseLost: 这张卡已经不归我了（立刻停手，不重试）
            ValidationError: 生成失败
        """
        quiz_set_id = self._parse_uuid(set_id, "试题集不存在")

        # 只读一次存在性就把连接还掉：后面每一步都是几秒到几分钟的外部调用
        async with self._session() as session:
            exists = await session.get(QuizSet, quiz_set_id) is not None
        if not exists:
            raise NotFoundException("试题集不存在")

        # 重试期间沿用同一个会话标识：换标识等于换会话，网关侧复用会断
        session_id = _quiz_session_id(set_id, session_id)
        # 这道题的总闸：3 次外层重试共用它，每次调用再各自被 150s 压一次。
        # 它在重试循环之外算一次，否则「3 次重试」等于把上界乘 3。
        step_deadline_at = time.monotonic() + _QUIZ_STEP_BUDGET_S

        for attempt in range(max_retries):
            try:
                # 1. LLM 生成题目（无 session：不持连接）
                generated = await self._generate_quiz_by_llm(
                    topic=topic,
                    evidence=evidence,
                    session_id=session_id,
                    knowledge_point=knowledge_point,
                    avoid_questions=avoid_questions,
                    quiz_type=quiz_type,
                    source=source,
                    blocked_question=blocked_question,
                    step_deadline_at=step_deadline_at,
                )
                # 落库前定型：模型给了什么不算，**这套允许什么**才算（§6.5）
                generated = _coerce_quiz_type(generated, quiz_type)
                # 顺序固定在定型**之后**、只对选择题跑：降级成填空的题没有选项可判
                if generated.get("options") and not _options_fit_answer(
                    generated["options"], generated.get("correct_answer", "")
                ):
                    logger.warning(
                        "quiz_options_mismatch",
                        slot=slot,
                        options=len(generated["options"]),
                    )
                    # 降级成填空题：这道题从此永远可判（对照 §9.3，不丢弃、不重问）
                    generated = {**generated, "options": None}
                # 内存里先比一遍整套题干：省一次 INSERT 往返，也省一次锁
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

                # 2. 存库（_save_quiz 自己开短事务）；撞槽时返回 None
                quiz = await self._save_quiz(
                    set_id=quiz_set_id,
                    slot=slot,
                    lease_token=lease_token,
                    question=generated["question"],
                    correct_answer=generated.get("correct_answer", ""),
                    options=generated.get("options"),
                    explanation=generated.get("explanation"),
                    evidence=evidence,
                    knowledge_point=knowledge_point,
                    exam_question_id=exam_question_id,
                    source_question_label=source_question_label,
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
                    knowledge_point_id=quiz.get("knowledge_point_id"),
                )

                return quiz

            except DuplicateQuizError as exc:
                # **必须排在最前**：它也是 Exception，落到最后那支就会被当成「生成失败」
                # 重试三次、最后包成 ValidationError，卡片上就看不到「重复」这个原因了。
                if duplicate_retries > 0:
                    duplicate_retries -= 1
                    blocked_question = exc.question
                    logger.warning(
                        "quiz_duplicate_requestion",
                        set_id=str(quiz_set_id),
                        slot=slot,
                        question_len=len(blocked_question or ""),
                    )
                    # 同一次调用的 step_deadline_at 继续用：重问不是新的一次出题，
                    # 不该再买一份预算
                    continue
                raise DuplicateQuizError(
                    "与这套里已有的题目重复，重问一次仍未通过",
                    question=exc.question,
                    existing_id=exc.existing_id,
                ) from exc
            except (NotFoundException, LeaseLost):
                # 套卡在生成途中被删了：重试三次只会白烧三次额度，直接把 404 交出去。
                # 丢租约同理，而且更严格：R2 §6.3 要的是「立刻停、不重试」，被下面的
                # `except Exception` 接住会变成 3 次 LLM 全烧，最后抛 ValidationError，
                # worker 那条 `except LeaseLost: raise` 永远收不到。
                raise
            except Exception as e:
                logger.error(
                    "quiz_generation_error",
                    error=str(e),
                    attempt=attempt + 1,
                )
                if attempt == max_retries - 1:
                    # 最后一次重试也失败，抛异常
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
        source: str = "material",
        blocked_question: str | None = None,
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
            topic=topic,
            evidence=evidence,
            knowledge_point=knowledge_point,
            avoid_questions=avoid_questions,
            quiz_type=quiz_type,
            source=source,
            blocked_question=blocked_question,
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

    async def _save_quiz(
        self,
        *,
        set_id: uuid.UUID,
        slot: int,
        lease_token: int,
        question: str,
        correct_answer: str,
        options: list[str] | None,
        explanation: str | None = None,
        evidence: list[dict] | None = None,
        knowledge_point: dict | None = None,
        exam_question_id: str | None = None,
        source_question_label: str | None = None,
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
            # 这段 token 在生成时**已经付过了**，删掉只是把结果扔掉；留着是错题讲解
            explanation=explanation,
            created_at=now,
            updated_at=now,
            source_chunk_ids=source_ids,
            source_pages=source_pages,
            source_file_id=_optional_uuid(source_file_id),
            knowledge_point_id=_optional_uuid(point_id),
            exam_question_id=_optional_uuid(exam_question_id),
            source_question_label=source_question_label,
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
                id, set_id, slot, question, correct_answer, options, explanation,
                created_at, updated_at, source_chunk_ids, source_pages,
                source_file_id, knowledge_point_id,
                exam_question_id, source_question_label
            )
            SELECT :id, :set_id, :slot, :question, :correct_answer,
                   CAST(:options AS jsonb), :explanation,
                   :created_at, :updated_at,
                   CAST(:source_chunk_ids AS jsonb), CAST(:source_pages AS jsonb),
                   :source_file_id, :knowledge_point_id,
                   :exam_question_id, :source_question_label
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
            "explanation": explanation,
            "created_at": now,
            "updated_at": now,
            "source_chunk_ids": _json_or_none(source_ids),
            "source_pages": _json_or_none(source_pages),
            "source_file_id": quiz.source_file_id,
            "knowledge_point_id": quiz.knowledge_point_id,
            "exam_question_id": quiz.exam_question_id,
            "source_question_label": quiz.source_question_label,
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
                # 同一道题的**内容**已经有行了（并发排期 / 软约束失效）：抛异常，让调用
                # 方去重问。它与「撞槽」（返回 None）「丢租约」（抛 LeaseLost）是三件不
                # 同的事，合并成一个返回值就是把判断藏进调用方的猜。
                #
                # 这条 SQL 查重只能按原文相等（加表达式索引不在本单范围），所以真正的
                # 主判据在内存里（`_duplicate_question`）；这里是竞态兜底，两条路收敛到
                # 同一个异常。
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
        "options": quiz.options,
        "explanation": quiz.explanation,
        "knowledge_point_id": (
            str(quiz.knowledge_point_id) if quiz.knowledge_point_id else None
        ),
        # 按题出题的出处（P2 §6.3）：worker 的日志与「这道题来自哪一道题」都读它
        "exam_question_id": (
            str(quiz.exam_question_id) if quiz.exam_question_id else None
        ),
        "source_question_label": quiz.source_question_label,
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
