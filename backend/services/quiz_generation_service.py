"""题目生成服务：按勾选资料出题 + LLM 生成题目 + 失败重试。

## 一次「按资料出题」的完整链

1. **校验**：`validate_file_ids()` 在接口落库前跑，把越权/未启用/没向量/类型不符的
   文件挡在 400（§2.2）。它返回「这次真正要用的文件 id」，接口把它写进
   `quiz_sets.source_file_ids`。**试卷不是出题来源**（S5）：它切成题之后挂到知识点上
   当参考题，不参与生成
2. **题库**：`prepare_quiz_sources()` 先 `_seed_file_points` 让每份文件并行
   `ensure_file_points`（文件级清单，跨套复用）并复制进 `quiz_set_knowledge_points`
3. **选点**（Q3）：`_point_candidates` 一条 SQL 派生每个点的状态（薄弱 / 套龄 /
   曝光 / 文件 / 节），`point_selection.select_points` 迭代取前 2 随机 1 个。
   **所有约束都是乘性因子，没有硬拦**——分数恒正，所以候选永不为空、`M` 道永远
   出得满（施工单 §1.4 ②）
4. **证据**：`_point_evidence` 只从 `knowledge_point_evidence` 取块，且限定在勾选的
   文件里
5. **生成**：prompt 带知识点 + 支撑片段（带页码）+ 已出题题干（防重复），
   `max_tokens=32000`，末尾要求只返回 JSON；截断单独记日志

一个候选都拿不到时退回 `_prepare_degraded`（抽样 → 按套提炼 → 轮流分配）：那条路
的点没有笔记本级身份，进不了选点统计，但它保证「一张卡不会是 0 道题」。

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
from services import point_selection
from services.answer_text import normalize_answer, normalize_question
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

# 简答题的要求段（Q4）。`correct_answer` **必须是要点式**：判卷是逐条核对要点覆盖
# （见 `services/quiz_judge_service.py`），一句话的参考答案没有可比对象，模型判卷
# 就只能凭感觉。条数 3–5 是判卷 prompt 里「命中 X/Y 条」那个分母的来源。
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

# 示例里的 `\n` 是**字面量**（JSON 字符串里的换行转义）：写成真换行，模型就会照着
# 把 JSON 拆成几行，解析直接失败。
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

# 允许生成的题型。顺序与 `services/quiz_set_service.QUIZ_TYPES` 一致（同一份语义只写
# 一份名字）；这里再列一次是因为 prompt 渲染属于本文件，不该为一个常量反向依赖。
QUIZ_TYPES = ("single_choice", "fill_blank", "short_answer")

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

# 每个片段/页最多提炼几个知识点（§3.2 的约束 2）。与「一个点出几题」不是同一条规则：
# 这里限的是「一页吐几个概念」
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


def _render_quiz_prompt(
    *,
    topic: str | None,
    evidence: list[dict] | None,
    knowledge_point: dict | None = None,
    avoid_questions: list[str] | None = None,
    quiz_type: str = "single_choice",
    blocked_question: str | None = None,
) -> str:
    """渲染出题 prompt。纯函数：同样的入参永远得到同一段文字。

    `quiz_type` 决定要求段与示例块（§6.7）。

    开头那句「生成一道 … 的 ?? 题目」里的 ?? 按这个顺序取（Q3 起的口径）：

    1. 知识点所在章节（主路径每一题都有知识点，所以这是常态）
    2. 「课件片段」——有片段没知识点，即降级路径
    3. 用户填的方向——只在**凭常识出题**（连片段都没有）时当 flavor
    4. 兜底的「数据库系统」

    `topic` 的**选点**作用不在这里：它是 `point_selection.topic_factor`（×1.5 的软
    因子，匹配不上就是 1.0），管的是「先考哪几个点」，不是「能考哪些点」。所以
    prompt 里它最多是一句方向提示，界面文案也不承诺「只考这个方向」。

    有片段时绝不能落回「数据库系统」：真实链路上就是这样给编译原理的课件出了一道
    「关系数据库中主键约束」的题。
    """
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
    """片段进提炼 prompt 的那一小段正文（超长截断，末尾留省略号）。"""
    return _trim(row.get("content"))


def _render_extraction_prompt(
    chunks: list[dict],
    *,
    topic: str | None = None,
    session_context: str | None = None,
    mode: str = "material",
) -> str:
    """渲染知识点提炼 prompt（§3.2 的草稿 + 方向/上下文引导 + 两种模式）。

    `mode` 只换模板与片段抬头，不改流程：
    - `material`：按页码分层的退回路径，chapter 由模型给（今天它给得像样）
    - `section`：按节分题路径，节路径由服务端填（模型不用猜 chapter）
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


def _settled_quiz_type(generated: dict, wanted: str) -> str:
    """这道题**落库时**该记成哪个题型（`quizzes.quiz_type` 的唯一来源）。

    判据与 `_coerce_quiz_type` 同一条：`options` 是不是 ≥2 个的字符串列表——是就说明
    模型真出成了一道能选的选择题，按选择题存；不是就是「没有选项」的那一类，跟着
    `wanted` 走（`fill_blank` 或 `short_answer`）。

    为什么不能直接用 `wanted`：模型可能没按要求的类型出题（`_coerce_quiz_type` 就是
    为这件事写的），记成 `wanted` 会让界面给一道有选项的题渲染填空框。反过来记成
    `single_choice` 也不行——填空/简答没有选项，渲染出一排空按钮更糟。

    调用点必须在 `_coerce_quiz_type` 与「选项对不上答案就降级成填空」**之后**：
    那两步都会改 `options`，提前算就把降级结果记丢了。
    """
    options = generated.get("options")
    if isinstance(options, list) and len(options) >= 2:
        return "single_choice"
    return wanted if wanted in ("fill_blank", "short_answer") else "fill_blank"


def _coerce_quiz_type(generated: dict, wanted: str) -> dict:
    """模型给的题与请求类型不符时**降级，不丢弃**（§6.5）。

    判据只有一条：`options` 是不是 ≥2 个的字符串列表（能不能当选择题做）。
    降级后的题仍然是可判分的合法题，只是题型可能不在勾选集合里——这比空一个位置好：
    重问要多烧一次 150s 调用，丢弃要让用户看到 4/5。
    """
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
        # 选择缺少可用选项（空列表 / 只有 1 个）→ 当填空题存
        return {**generated, "options": None}
    # 要填空却拿回选项：**保留 options 当选择题存**。丢掉它就变成填空题，与「当选择
    # 存」自相矛盾（施工单 §6.5 那格的措辞如此，这里按语义取「选择题」这一半）。
    return generated


def _options_fit_answer(options: list[str] | None, correct_answer: str) -> bool:
    """选项里有没有「就是答案」的那一项：`normalize_answer` 之后**完全相等**。

    这是「这道选择题还能不能做」的唯一判据。对不上就降级成填空题（调用点在
    `generate_one` 的重试循环里：先定型、再判选项、最后落库）。

    ## 为什么判据是「归一化后全等」，不是「互为子串」（Q5b §4.2）

    互子串会放行这种题：`correct_answer = "原子的"`、选项里有 `"属性值必须是原子的"`。
    看起来「选项里确实有答案」，但用户点中它时，判分拿 `normalize_answer` 比的是两个
    不同的字符串，**点对了也判错**——一道必然判错的题比一道填空题糟得多。

    收紧的代价只是这张卡少一道选择题（降级成填空，记 `quiz_options_mismatch`），
    收益是每道留下的选择题都真的可判。

    ## 为什么用判分那套归一化

    判分对两侧用同一个 `normalize_answer`（剥行首选项前缀 / 全角转半角 / 去空白标点
    / casefold）：`options: ["B. 20%"]` + 裸 `correct_answer: "20%"` 在判分眼里相等，
    在这条判据里也必须相等，否则出题 prompt 教的正常写法会被自己降级掉。
    """
    answer = normalize_answer(correct_answer)
    if not answer:
        return False
    return any(normalize_answer(option) == answer for option in options or [])


def _page_from_raw(value: object) -> int | None:
    """模型给的页码：能转成整数就用，不能就当没给。"""
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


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
      `heading_path`（不信模型给的章节名）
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

    **只在降级路径上用了**（`_prepare_degraded`）：那条路的点来自「按套抽样提炼」，
    没有 `knowledge_point_evidence` 行可查，证据只能从抽样池里按单元现筛。主路径
    的收口在 `_point_evidence`（一条 SQL 按点的证据行取块），两者不要混用。

    按节比 `section_idx`：DOCX 没有页码，只比页会让整份文件的片段都算「同页」，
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
    per_point_limit: int = 2,
) -> list[dict]:
    """轮流分配知识点：先给每个点 1 题，再给还能用的点第 2 题。

    **只在降级路径上用了**（`_prepare_degraded`）。主路径由
    `point_selection.select_points` 取代，那里点内是 `0.25` 缩水（不设上限、也不
    会少出题）；这一条仍留着「同一点最多 2 题」，因为降级路径没有缩水因子可依。

    `used` 是这张套卡里每个知识点**已经**出了几题。每一轮都从「出得最少的点」
    开始：新卡时大家都是 0，退化成按提炼顺序轮流；补缺额时则是接着上次的进度排，
    不会因为重跑一次就把前几个点出到第 2 遍。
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
    """单元（节 / 页）的身份：`(文件 id, 节号或页号)`。

    这一对是**节因子**与降级路径挑证据的键（`point_selection.section_key` 与它同
    口径），也是知识点落库时的 `section_idx`。

    两种单元的字段名不同（`section_idx` / `page_number`），这里收口一次：往上层传的
    永远是这一对。
    """
    if unit.get("section_idx") is not None:
        return (str(unit["file_id"]), int(unit["section_idx"]))
    # 两种形状都要认：chunk 行叫 `page_number`，知识点行（`_load_points`）叫 `page`。
    # 只认前者的话，没有节的知识点会全落到「第 0 页」这个键上，配额永远找不到自己的点
    page = unit.get("page_number")
    if page is None:
        page = unit.get("page")
    return (str(unit["file_id"]), int(page) if page is not None else 0)


def _point_band(point: dict) -> tuple[str, int | None]:
    """知识点属于哪个单元：有 `section_idx` 按节，否则按页。

    与 `_unit_key` 必须给出同一对值，否则「按节分题」会静默漏掉整节（知识点算到了
    另一个键上，配额找不到自己的点，只能少出题）。
    """
    return _unit_key(point)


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
        file_ids: list[str] | None,
    ) -> list[str] | None:
        """校验并解析「这次出题用哪几份文件」（§2.2）。

        每个 file_id 必须同时满足：属于该笔记本、笔记本是当前用户的、`is_enabled`、
        `category='material'`、`chunks.embedding` 至少有一行非空（没向量化的课件出不了
        题）。任何一个不满足 → 400，只报个数不回显 id（否则接口就成了「这个 id 存不
        存在」的探测面）。

        **试卷不是出题来源**（S5）：它切成题之后挂到知识点上当参考题，不参与生成。
        所以这里固定按 `category='material'` 筛，勾进来的试卷天然落进 `invalid`——
        界面只列课件，这一条是防老前端与直调接口的兜底。

        Returns:
            这次真正要用的文件 id 列表；None 表示不按资料出题

        Raises:
            NotFoundException: 笔记本不存在
            PermissionException: 笔记本不是当前用户的
            BadRequestError: 文件不合法，或没有可出题的课件
        """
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
                category=FILE_CATEGORY_MATERIAL,
                need_embedding=True,
            )

        # 去重但保持用户给的顺序：抽样与落库都按这个顺序，行为可复现
        wanted = list(dict.fromkeys(str(file_id) for file_id in (file_ids or [])))

        if not wanted:
            if not allowed:
                raise BadRequestError("这个笔记本没有可出题的课件")
            return allowed

        allowed_set = set(allowed)
        invalid = [file_id for file_id in wanted if file_id not in allowed_set]
        if invalid:
            # 只报个数、不回显 id：回显等于给了一个「这个 id 存不存在」的探测面
            raise BadRequestError(
                f"有 {len(invalid)} 份资料不能用来出题"
                "（未启用、没有向量，或试卷不能作为出题来源）"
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
    # 2.5 选点（Q3 的选题单位是知识点，不是节）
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
        deadline_at: float | None = None,
    ) -> dict:
        """一套卡开跑前的资料上下文：选点 → 从证据表取块 → 出题（施工单 §5）。

        **只有一条路**（Q3 起）：选题单位是知识点，不是节。

        1. `_seed_file_points`：对选中文件并行 `ensure_file_points`，拿到清单的按
           (点, 文件) 复制进 `quiz_set_knowledge_points`。**它只服务详情页展示**
           （「本套覆盖的知识点」），复制的是**全部候选点**，所以绝不能拿它当曝光信号
        2. `_point_candidates`：一条 SQL 派生每个点的状态（薄弱 / 套龄 / 曝光 /
           文件 / 节），点的文件归属按证据块判、且限定在勾选范围内
        3. `point_selection.select_points`：迭代 `count` 次，每轮取前 2 随机 1 个
        4. `_point_evidence`：证据只从 `knowledge_point_evidence` 取

        一个候选都拿不到时（文件级提炼全失败、或证据都不在勾选的文件里）退回
        `_prepare_degraded`：按片段直接出题，题目没有知识点指向。**一张卡出 0 道
        是最差的结果**，所以这条兜底不删。

        Args:
            deadline_at: 这一步的**绝对**预算终点（`time.monotonic()` 口径）。由
                worker 按「这一轮还剩多少」算好传进来；不传就在这一步现算一份等长的
                （见 `_SOURCES_BUDGET_S`），直接调用方（测试、脚本）因此也拿到同样的
                上界，不会变成「无预算」。

        Returns:
            `{"sources": [{knowledge_point|None, evidence}, ...], "note": str|None}`。
            主路径的长度**恒等于** `count`：分数恒正 → 候选永不为空 → §4 的
            「M > N 不 partial、不拒绝建卡」。`note` 是降级说明，没有降级就是 None
        """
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
            # 本套已出题数：补缺额重跑时 > 0，三个套内因子从这里接上前面的进度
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
        """选点的候选行：施工单 §2.1 那条 SQL（一条查完，不建表）。

        **两个 CTE 都必须穿过 `quiz_set_knowledge_points`**：`quizzes.knowledge_point_id`
        指向的是那张表的**行 id**（每套新建一批行），不是笔记本点 id。按
        `q.knowledge_point_id` 分组会把同一个笔记本点当成「每套一个不同的点」，于是
        `used_count` 恒为 1、`sets_since_last_use` 恒为 1、与 `nkp.id` 一个都对不上
        ——全员 `n=0`、`weak=0.5`，选点静默退化成「全都没考过」的随机（**不报错**）。

        `JOIN LATERAL ... WHERE c.file_id = ANY(:file_ids)` 内连接顺手排掉两类点：
        「一条证据都没有」与「证据都不在勾选的文件里」。点的文件归属按**证据块**判，
        这与老 `_section_usage` 按套卡行分组不是一回事（套卡行是复制来的快照）。

        `K = WEAKNESS_WINDOW = 3`：只看最近 3 次作答，所以 `weak ∈ [0.2, 0.8]`。

        **`sets_ordered` 必须排掉当前这一套**（`id <> :set_id`）：套卡行在建卡时就
        插进去了，算进排名它永远是 `set_index = 1`，于是「上一套考过」变成 2、
        被读成 `decay(2)=0.8`——`decay(1)=0.5` 永远不会触发，施工单 §1.4 的
        「刚考过严格排最后」当场失效（`0.8 × 0.8 × 0.909 = 0.582 > 0.5`，刚考过的
        弱点会压过所有未考点）。排掉之后 `1 = 上一套` 才与施工单的映射一致；
        `used` 那一段用 LEFT JOIN，让**本套**已有的题照样计进曝光
        （`MIN(NULL)` 被忽略，套龄只由别的套决定）。
        """
        if not file_ids:
            return []
        sql = """
            WITH sets_ordered AS (
                SELECT id,
                       ROW_NUMBER() OVER (ORDER BY created_at DESC, id DESC) AS set_index
                  FROM quiz_sets
                 WHERE notebook_id = :notebook_id
                   AND id <> :set_id
            ),
            attempts AS (
                SELECT k.point_id AS point_id,
                       h.is_correct,
                       ROW_NUMBER() OVER (
                           PARTITION BY k.point_id
                           ORDER BY h.created_at DESC, h.attempt_number DESC
                       ) AS rn
                  FROM user_quiz_history h
                  JOIN quizzes q ON q.id = h.quiz_id
                  JOIN quiz_set_knowledge_points k ON k.id = q.knowledge_point_id
                 WHERE h.user_id = :user_id
                   AND h.notebook_id = :notebook_id
                   AND h.judge_status = 'done'
                   AND k.point_id IS NOT NULL
            ),
            recent AS (
                SELECT point_id,
                       SUM(CASE WHEN NOT is_correct THEN 1 ELSE 0 END) AS wrong,
                       COUNT(*) AS n
                  FROM attempts
                 WHERE rn <= :window
                 GROUP BY point_id
            ),
            used AS (
                SELECT k.point_id AS point_id,
                       MIN(so.set_index) AS sets_since_last_use,
                       COUNT(*)          AS used_count
                  FROM quizzes q
                  JOIN quiz_set_knowledge_points k ON k.id = q.knowledge_point_id
                  LEFT JOIN sets_ordered so ON so.id = q.set_id
                 WHERE k.point_id IS NOT NULL
                 GROUP BY k.point_id
            )
            SELECT nkp.id::text                          AS point_id,
                   nkp.name                              AS name,
                   COALESCE(r.wrong, 0)                  AS wrong,
                   COALESCE(r.n, 0)                      AS n,
                   COALESCE(u.sets_since_last_use, 0)    AS sets_since_last_use,
                   COALESCE(u.used_count, 0)             AS used_count,
                   ev.file_id::text                      AS file_id,
                   ev.section_idx                        AS section_idx,
                   ev.page_number                        AS page,
                   ev.heading_path                       AS heading_path
              FROM notebook_knowledge_points nkp
              LEFT JOIN recent r ON r.point_id = nkp.id
              LEFT JOIN used   u ON u.point_id = nkp.id
              JOIN LATERAL (
                    SELECT c.file_id, c.section_idx, c.page_number, c.heading_path
                      FROM knowledge_point_evidence e
                      JOIN chunks c ON c.id = e.chunk_id
                     WHERE e.point_id = nkp.id
                       AND c.file_id = ANY(CAST(:file_ids AS uuid[]))
                     ORDER BY c.chunk_index, c.id
                     LIMIT 1
                   ) ev ON true
             WHERE nkp.notebook_id = :notebook_id
        """
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(sql),
                    {
                        "notebook_id": uuid.UUID(str(notebook_id)),
                        "user_id": user_id,
                        "file_ids": list(file_ids),
                        "set_id": uuid.UUID(str(set_id)),
                        "window": point_selection.WEAKNESS_WINDOW,
                    },
                )
            ).mappings().all()
        return [dict(row) for row in rows]

    async def _set_usage(
        self, set_id: str
    ) -> tuple[dict[str, int], dict[str, int], dict[tuple[str, int | None], int]]:
        """这张套卡**已经**出了几题：点 / 文件 / 节三个粒度（三个套内因子的起点）。

        只数真正生成了题的槽（`quizzes`），**不数** `quiz_set_knowledge_points`：
        后者在选点前就被 `_seed_file_points` 用全部候选点填满了，拿它当「已出题数」
        等于所有点一开场就被缩过水——审计 F4 那个坑换了个粒度而已。

        返回 `(point_counts, file_counts, section_counts)`，键与
        `point_selection.section_key` 同一口径（没有节时退回页号）。
        """
        try:
            sid = uuid.UUID(str(set_id))
        except (ValueError, AttributeError, TypeError):
            return {}, {}, {}
        sql = """
            SELECT kp.point_id::text AS point_id,
                   kp.file_id::text  AS file_id,
                   kp.section_idx    AS section_idx,
                   kp.page           AS page,
                   COUNT(*)          AS used
              FROM quizzes q
              JOIN quiz_set_knowledge_points kp ON kp.id = q.knowledge_point_id
             WHERE q.set_id = :set_id
             GROUP BY kp.point_id, kp.file_id, kp.section_idx, kp.page
        """
        async with self._session() as session:
            rows = (
                await session.execute(text(sql), {"set_id": sid})
            ).mappings().all()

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
        """被选中的点 → 这张套卡里的知识点行（`quiz_set_knowledge_points` 那一行）。

        为什么必须有这一行：`quizzes.knowledge_point_id` 指向的是**套卡表**的行 id，
        而选点拿到的是笔记本级的点。没有这一行，题目就丢了指向（详情页看不到「这题
        考哪个点」，`used` / `weak` 两个 CTE 也数不到它）。

        正常路径上这些行已经由 `_seed_file_points` 复制好了（它复制的是全部候选点），
        这里只补**没有**的那几个——例如文件级提炼此刻失败、但历史证据还在的点。不补
        会写出重复行，所以先按 `(point_id, file_id)` 查一遍。
        """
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
        """每个被选中的点在这一套里可用的证据块（施工单 §5.1）。

        证据只从 `knowledge_point_evidence` 取：那是「这个点出现在哪些块里」的**唯一**
        事实来源。老的 `_support_evidence` 是拿抽样池按 (文件, 节) 现猜的，猜错就是
        「题面讲这节、证据是别的节」——本单要修的正是这个。

        `c.file_id = ANY(:file_ids)` 再限定一次：同一个点的证据可能落在没勾选的文件里
        （同一本书的两个 PDF），那种块不该进这道题的 prompt。

        每个点最多 `limit` 段：再多也读不出新信息，只会挤掉题干。
        """
        if not point_ids or not file_ids:
            return {}
        sql = """
            SELECT e.point_id::text AS point_id,
                   c.id::text       AS chunk_id,
                   c.file_id::text  AS file_id,
                   c.page_number    AS page_number,
                   c.section_idx    AS section_idx,
                   c.heading_path   AS heading_path,
                   c.content        AS content,
                   COALESCE(nf.display_name, f.original_filename) AS doc_title
              FROM knowledge_point_evidence e
              JOIN chunks c ON c.id = e.chunk_id
              JOIN files f ON f.id = c.file_id
              LEFT JOIN notebook_files nf ON nf.file_id = c.file_id
                   AND nf.notebook_id = :notebook_id
             WHERE e.point_id = ANY(CAST(:point_ids AS uuid[]))
               AND c.file_id = ANY(CAST(:file_ids AS uuid[]))
             ORDER BY e.point_id, c.chunk_index, c.id
        """
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(sql),
                    {
                        "notebook_id": uuid.UUID(str(notebook_id)),
                        "point_ids": list(point_ids),
                        "file_ids": list(file_ids),
                    },
                )
            ).mappings().all()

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

        **它只服务两件事**：提炼（题库从哪来，必须留）与详情页的「本套覆盖的知识点」。
        它复制的是**全部候选点**，所以**绝不参与选点信号**——曝光与套龄只读
        `quizzes`（实际生成过的题），否则每套一开场所有点就都被算成「刚考过」
        （审计 F4，验收 #22 钉这条）。

        为什么第 3 步是「一个 (点, 文件) 一行」，而不是「一个点一行」：一个概念可能
        同时出现在两份课件里。若只落一行，那个点只会挂到某一份文件与它的一节上，
        另一份文件里的那个点就少了「本套覆盖」的展示行，也就少了一份题面来源。

        「拿不到」的四种情况都只记一条 `file_points_unavailable` 并原样放过——
        下游自然退回 `_prepare_degraded`，本套题照出。**不在这里降级出题**：那是
        另一条路径的判断，放在这里会让「本套到底走哪条路」有两个决定点。
        """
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
        """兜底路径（这条笔记本一个能出题的知识点都没有）：抽样 → 提炼 → 轮流分配。

        什么时候走到这里：`_seed_file_points` 一份清单都没拿到（扫描件没有文字层、
        提炼两次都失败、模型回了空清单），而且历史里也没有带证据的点。

        这一段刻意保持 Q1 时的行为不变：它对「文件级提炼坏了、但按套提炼还能抢救」
        的课件是唯一一条能出题的路（底层两种提炼的 prompt 与批次都不同）。代价是它
        产出的点没有笔记本级身份（`point_id` 为 NULL），进不了选点 SQL 的统计——
        与「P1 之前的老行不进 per-point 统计」同一口径（施工单 §2.3 ①）。

        为什么不把这条也改成「选点」：这里根本没有可用于选点的状态（没有曝光、没有
        作答历史、没有证据表行），硬套只会把「一张卡 0 道题」的风险换回来。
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
                # 笔记本级那一行（P1 双写的另一半）。S5 之后只有参考题查询用它，
                # 老行这里是 None（P2 之前没有这道桥）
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
        冗余的装饰：套内三个因子按 `(file_id, section_idx)` 分组、`_ensure_set_rows`
        按 `(point_id, file_id)` 找行、详情页直接显示它。新行只填 `point_id` 的话，
        节因子与文件因子会静默落到垃圾键上。

        `point_id` 可空：按套抽样提炼出来的点（降级路径）没有笔记本级那一行，
        它们只有老列。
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
        blocked_question: str | None = None,
        duplicate_retries: int = 1,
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
                    # 定型之后才算（顺序不能换）：上面两步都可能改 options
                    quiz_type=_settled_quiz_type(generated, quiz_type),
                    explanation=generated.get("explanation"),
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
        quiz_type: str,
        explanation: str | None = None,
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

        `quiz_type` 同理必填、无默认值：它是**定型之后**的题型（`_coerce_quiz_type`
        的输出），不是请求里那一格要的类型。给个默认值就成了「模型没按类型出题时
        静默记成选择题」，而简答题/填空题的错记在界面上是「渲染了错的作答控件」。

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
            # 定型之后的题型（见 docstring）：这一列是读侧唯一依据，猜不出来
            quiz_type=quiz_type,
            options=options,
            # 这段 token 在生成时**已经付过了**，删掉只是把结果扔掉；留着是错题讲解
            explanation=explanation,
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
                id, set_id, slot, question, correct_answer, options, explanation,
                quiz_type,
                created_at, updated_at, source_chunk_ids, source_pages,
                source_file_id, knowledge_point_id
            )
            SELECT :id, :set_id, :slot, :question, :correct_answer,
                   CAST(:options AS jsonb), :explanation,
                   :quiz_type,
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
            "explanation": explanation,
            "quiz_type": quiz_type,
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
        "quiz_type": quiz.quiz_type,
        "options": quiz.options,
        "explanation": quiz.explanation,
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
