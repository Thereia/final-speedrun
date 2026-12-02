from contextlib import contextmanager
from contextvars import ContextVar
import time

from langchain_core.tools import tool
from config import get_chat_client


class _LazyClient:
    """模块级占位：真正取客户端推迟到调用时。

    不能写成 `_llm = get_chat_client()`：那是**导入时**绑定，界面上改了模型配置、
    `get_chat_client` 的 lru_cache 被清掉重建之后，这里还捏着旧的那一个。

    保留模块级名字 `_llm` 是为了既有测试可以直接把它替换成假客户端——它们 patch
    的就是这个名字。`__getattr__` 委托过去，两边都成立。
    """

    def __getattr__(self, name: str):
        return getattr(get_chat_client(), name)


_llm = _LazyClient()


# 一次加工工具的模型调用预算（秒）。外层 `asyncio.wait_for` 是 60s
# （agent/nodes.py 的 TOOL_TIMEOUT_S）；取 50 是为了让客户端先到点：
# 相等会让 wait_for 先抛出 CancelledError→TimeoutError，客户端写好的「谁的调用、
# 试了几次」就白写了，而且被取消的 to_thread 线程还在跑。
TOOL_LLM_BUDGET_S = 50.0

# 当前轮次所属的会话 id。
#
# 为什么用 ContextVar 而不是参数：这些函数是 LangChain @tool，入参 schema 会
# 暴露给模型，塞一个 session_id 进去等于让模型自由填写，既污染 schema 又不可靠。
#
# 为什么这里安全：工具节点在 async 代码里 set，随后用 asyncio.to_thread 执行
# 工具；to_thread 会复制当前 context，工具里照样读得到。若把 to_thread 换成别的
# 线程池或手工起线程，必须显式 copy_context，否则这里会静默拿到 None。
_session_id: ContextVar[str | None] = ContextVar("tool_session_id", default=None)

# 本轮证据片段：图里的工具节点在执行加工工具前 set，工具 prompt 从这里取。
# 与 session_id 同样用 ContextVar：工具的入参 schema 会暴露给模型，把证据塞进
# 参数等于让模型自己决定「依据什么」，既不可靠也绕过检索范围。
_evidence: ContextVar[str | None] = ContextVar("tool_evidence", default=None)


@contextmanager
def tool_evidence(text: str | None):
    """在一段同步代码内固定本轮证据，供其内部所有加工工具共享。"""
    token = _evidence.set(text)
    try:
        yield
    finally:
        _evidence.reset(token)


@contextmanager
def tool_session(session_id: str | None):
    """在一段同步代码内固定当前会话，供其内部所有工具调用共享。"""
    token = _session_id.set(session_id)
    try:
        yield
    finally:
        _session_id.reset(token)


def _call_llm(prompt: str) -> str:
    """工具的 LLM 调用：自动带会话头；有证据时把证据前置并要求只依据它。"""
    evidence = (_evidence.get() or "").strip() or "（本轮没有检索到任何片段）"
    prompt = (
        f"资料片段：\n{evidence}\n\n{prompt}\n\n"
        "要求：只依据上面的资料片段；片段里没写的直接说「资料未覆盖」，不要用常识补。"
    )
    return _llm.text(
        [{"role": "user", "content": prompt}],
        session_id=_session_id.get(),
        deadline_at=time.monotonic() + TOOL_LLM_BUDGET_S,
        stage="tool",
    )


@tool
def analogy_generator(concept: str, output_format: str = "一两行背景引入+类比+适用场景") -> str:
    """为抽象概念生成通俗类比，帮助建立直觉理解。

    Args:
        concept: 需要类比的概念（如"B+树索引"）
        output_format: 输出格式模板（由模型在 tool 调用参数里给出，服务端不再注入）
    """
    prompt = f"""请为以下概念生成一个通俗易懂的类比，严格按照格式输出。

概念：{concept}
输出格式：{output_format}

要求：
- 类比必须来自日常生活，不要用另一个技术概念解释
- 先一两行点出背景，再给类比，最后说明适用场景
- 不超过 200 字"""
    return _call_llm(prompt)


@tool
def comparison_generator(concepts: str, output_format: str = "Markdown 表格") -> str:
    """对比两个或多个相似概念，生成对比表格。

    Args:
        concepts: 需要对比的概念列表，用逗号分隔（如"进程,线程,协程"）
        output_format: 输出格式（默认 Markdown 表格）
    """
    prompt = f"""请对以下概念进行对比，输出 Markdown 表格。

概念：{concepts}

表格列：概念 | 核心区别 | 资源占用 | 典型场景 | 记忆口诀
要求：每行不超过 20 字，简洁直接"""
    return _call_llm(prompt)


@tool
def knowledge_explainer(concept: str, depth: str = "detailed", output_format: str = "一两行背景引入+要点+适用场景") -> str:
    """深入讲解一个知识点，包含背景、原理、公式和场景。

    Args:
        concept: 需要讲解的知识点（如"LRU缓存淘汰算法"）
        depth: 讲解深度，brief/detailed/deep
        output_format: 输出格式模板（由模型在 tool 调用参数里给出，服务端不再注入）
    """
    depth_instruction = {
        "brief": "简明扼要，100 字以内，只给核心结论",
        "detailed": "适中详细，300 字以内，给背景+原理+例子",
        "deep": "深入全面，500 字以内，给背景+原理+推导+边界情况",
    }.get(depth, "适中详细，300 字以内")

    # 公式是可选项而不是必填项：默认模板曾写死「公式」，导致问「实验三怎么评分」
    # 这类根本没有公式的问题也会被硬塞一个无关公式。要求模型自己判断。
    prompt = f"""请讲解以下知识点，严格按照格式输出。

知识点：{concept}
输出格式：{output_format}
深度要求：{depth_instruction}

注意：只有当这个知识点本身存在公式时才给出公式；没有就跳过，不要为了凑格式编造。"""
    return _call_llm(prompt)


@tool
def exam_point_analyzer(content: str) -> str:
    """分析文本中的高频考点，输出考点清单和重要程度。

    Args:
        content: 课件或试卷文本内容
    """
    prompt = f"""分析以下课程内容，提取高频考点。

内容：
{content[:2000]}

输出格式（Markdown）：
## 高频考点
| 考点 | 重要程度（⭐1-5）| 题型 | 记忆要点 |
|------|--------------|------|---------|
（逐行列出，最多 10 条）

## 易混淆点
（2-3 条最容易搞混的概念对）"""
    return _call_llm(prompt)


@tool
def quiz_generator(concept: str, difficulty: str = "medium") -> str:
    """根据知识点生成练习题（路径C：日常学习模式使用）。

    Args:
        concept: 需要出题的知识点
        difficulty: 难度 easy/medium/hard
    """
    difficulty_map = {
        "easy": "选择题或填空题，考察基本概念",
        "medium": "简答题，需要解释原理或给出例子",
        "hard": "综合分析题，需要对比多个概念或分析边界情况",
    }
    prompt = f"""根据以下知识点出一道练习题。

知识点：{concept}
难度要求：{difficulty_map.get(difficulty, difficulty_map['medium'])}

输出格式：
**题目：**（题干）

**参考答案：**（详细解析，100-200 字）

**考察点：**（一行指出本题考察什么）"""
    return _call_llm(prompt)


# 工具注册表（Agent 通过此列表选择工具）
ALL_TOOLS = [
    analogy_generator,
    comparison_generator,
    knowledge_explainer,
    exam_point_analyzer,
    quiz_generator,
]

# 按路径分组（供 Agent 状态机按路径过滤）
PATH_TOOLS = {
    "A": [analogy_generator, comparison_generator, knowledge_explainer],  # 理解驱动
    "B": [exam_point_analyzer, knowledge_explainer],                       # 应试驱动
    "C": [knowledge_explainer, quiz_generator, analogy_generator],         # 日常学习
}
