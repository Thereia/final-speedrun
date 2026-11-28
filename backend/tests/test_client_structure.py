"""结构测试：模型调用只有一个出口（docs/archive/spec-r15-unified-model-calls.md §5）。

接缝 = 代码文本与 import 图本身。这一组断言不看行为，看**绕过的成本**：
下一个人直接拿 SDK 调模型、或者「调了客户端但没包 policy」，这里必须红。

为什么需要它（而不是靠 code review 与文档）：这条规则已经被违反过一次——R1 的
模块注释（llm/policy.py 开头）写着「每次外部调用都走这里」，而 `_ask_json` 与
`scripts/eval_preference_ab.py` 就在同一次提交里绕过了它。文字拦不住，测试能拦。

S1–S4 是文本/AST 命中，S5 是反射，S6 是 import 图：三条各自拦一类走样。
不连库、不连网。
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

from llm.chat import ChatClient
from parsers.embedding import EmbeddingService

pytestmark = pytest.mark.unit

BACKEND_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_ROOT.parent

# S1–S3 的扫描豁免：这些文件里出现 SDK 调用是设计的一部分。
# 加条目必须在**同一个提交**里，且理由写清「为什么不能走客户端」；
# `test_whitelists_stay_explicit_and_small` 会因为这个字典变大而红。
_ALLOWED = {
    "backend/llm/chat.py": "客户端自身：唯一允许碰 openai SDK 的地方",
    "backend/config.py": "装配层：唯一允许构造 SDK 客户端的地方",
    "backend/parsers/embedding.py": "embedding 客户端自身",
}

# S6 的 import 豁免：精确到「哪个文件允许 import 哪一族」。
# llm/policy.py 在表里是因为**分类**要 isinstance 两族的连接/超时异常
# （openai.APIConnectionError 不继承 httpx），它不构造客户端、也不发请求；
# 少了它，「连接断了要不要重试」就只能靠类名字符串猜。
_IMPORT_ALLOWED = {
    "backend/llm/chat.py": {"openai"},
    "backend/config.py": {"zhipuai"},
    "backend/llm/policy.py": {"openai", "zhipuai"},
}

# S4 的引用范围：policy 只该被两个客户端家族引用
_POLICY_ALLOWED_DIRS = ("backend/llm/",)
_POLICY_ALLOWED_FILES = {"backend/parsers/embedding.py"}

# S1–S3 的命中模式。
# 为什么 S1/S2 带结尾的 `(`：「裸调用」就是带括号那次。不带括号会把
# `llm/policy.py` 文档里的举例（`client.embeddings.create`）也算成命中，而那只是
# 一句说明。**方法引用**形态（`call_with_policy(client.chat.completions.create, …)`，
# 改前那条校验调用就是这样）由 S4 拦：那种写法必须先 import policy，而 S4 盯的就是
# 谁 import 了它。
# S3 只认「构造 SDK 客户端」：import 那一层由 S6 的 AST 断言精确到文件与族，
# 文本再抄一遍只会误伤 llm/policy.py 里合法的异常 import。
_SDK_PATTERNS = {
    "S1 直调 chat.completions": ".chat.completions.create(",
    "S2 直调 embeddings": ".embeddings.create(",
    "S3 构造 SDK 客户端": ("ZhipuAI(", "OpenAI("),
}

# 六个公开方法：谁少了预算参数，S5 立刻红
_BUDGET_METHODS = [
    (ChatClient, "text"),
    (ChatClient, "text_with_finish_reason"),
    (ChatClient, "json"),
    (ChatClient, "stream_with_tools"),
    (EmbeddingService, "embed_text"),
    (EmbeddingService, "embed_batch"),
]


def _backend_files() -> list[tuple[str, Path]]:
    """backend/ 下所有 .py（排除第三方、测试与缓存）。"""
    found: list[tuple[str, Path]] = []
    for path in sorted(BACKEND_ROOT.rglob("*.py")):
        parts = set(path.parts)
        if parts & {".venv", "tests", "__pycache__", "node_modules"}:
            continue
        found.append((path.relative_to(REPO_ROOT).as_posix(), path))
    return found


def _hits(patterns) -> list[str]:
    """按文本模式找命中（跳过白名单）。"""
    if isinstance(patterns, str):
        patterns = (patterns,)
    found: list[str] = []
    for relative, path in _backend_files():
        if relative in _ALLOWED:
            continue
        text = path.read_text(encoding="utf-8")
        for pattern in patterns:
            if pattern in text:
                found.append(f"{relative}: {pattern}")
    return found


def test_whitelists_stay_explicit_and_small():
    """白名单每加一条都是一次显式决定：数量上限必须有人手动改。"""
    assert len(_ALLOWED) <= 3, f"扫描豁免变多了：{sorted(_ALLOWED)}"
    assert len(_IMPORT_ALLOWED) <= 3, f"import 豁免变多了：{sorted(_IMPORT_ALLOWED)}"
    for entry, reason in _ALLOWED.items():
        assert reason.strip(), f"{entry} 没有写理由"
    assert not any(
        entry.startswith("backend/scripts/") for entry in _ALLOWED
    ), "scripts/ 永远不进白名单：脚本与业务代码用同一套出口"


def test_s1_no_direct_chat_completions_calls():
    """S1：白名单之外不许直接调 chat.completions.create。"""
    assert _hits(_SDK_PATTERNS["S1 直调 chat.completions"]) == []


def test_s2_no_direct_embeddings_calls():
    """S2：白名单之外不许直接调 embeddings.create。"""
    assert _hits(_SDK_PATTERNS["S2 直调 embeddings"]) == []


def test_s3_no_raw_sdk_client_construction():
    """S3：白名单之外不许自己造 SDK 客户端（造了就等于绕过 base_url/重试/超时）。"""
    assert _hits(_SDK_PATTERNS["S3 构造 SDK 客户端"]) == []


def _policy_binders() -> list[str]:
    """谁 import 了 llm.policy（AST，不是文本）。

    两种写法都算：`from llm.policy import call_with_policy` 与
    `from llm import policy`（后者再点出 `policy.call_with_policy`）。

    用 AST 而不是 grep 文档字符串：`exceptions.py` 的注释里就写着
    `llm.policy.call_with_policy`，文本匹配会把一句说明当成一次引用。
    """
    found: list[str] = []
    for relative, path in _backend_files():
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover - 不该发生
            continue
        for node in ast.walk(tree):
            names: list[str] = []
            module = ""
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.Import):
                module = ",".join(alias.name for alias in node.names)
            binds_policy = (
                module.startswith("llm.policy")
                and (not names or "call_with_policy" in names)
            ) or (module == "llm" and "policy" in names)
            if binds_policy:
                found.append(f"{relative}: import {module} {names}")
    return found


def test_s4_policy_is_only_bound_by_the_clients():
    """S4：call_with_policy 只被两个客户端家族引用。

    业务代码「调了客户端但自己再包一层 policy」是这里要拦的形态：它看起来像
    有兜底，实际上把预算与重试写了两遍，改一处忘一处。
    """
    offenders = [
        entry
        for entry in _policy_binders()
        if not entry.startswith(_POLICY_ALLOWED_DIRS)
        and entry.split(":", 1)[0] not in _POLICY_ALLOWED_FILES
    ]
    assert offenders == [], offenders


def test_s5_every_model_call_method_takes_a_budget():
    """S5：六个公开方法的签名里都有必填的 keyword-only `deadline_at`。

    用反射而不是 grep：grep 拦不住「参数名叫 timeout」这种走样，而反射问的是
    「这个方法收不收预算」，与实现无关。默认值也不许有——可选就是「可以不传」。
    """
    problems: list[str] = []
    for owner, name in _BUDGET_METHODS:
        parameters = inspect.signature(getattr(owner, name)).parameters
        parameter = parameters.get("deadline_at")
        if parameter is None:
            problems.append(f"{owner.__name__}.{name} 没有 deadline_at")
            continue
        if parameter.kind is not inspect.Parameter.KEYWORD_ONLY:
            problems.append(f"{owner.__name__}.{name} 的 deadline_at 不是 keyword-only")
        if parameter.default is not inspect.Parameter.empty:
            problems.append(f"{owner.__name__}.{name} 的 deadline_at 有默认值")
    assert problems == [], problems


def _imported_modules(path: Path) -> list[str]:
    """这个文件 import 了哪些模块（只看 Import / ImportFrom 节点）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.append(node.module)
    return modules


def test_s6_only_the_clients_import_the_sdk():
    """S6：全仓只有白名单里的文件能 import SDK，且精确到「哪一族」。

    为什么要有这一条：S1–S3 都是文本命中，只要把裸调用写进白名单文件
    （比如在 llm/chat.py 里加一句 `_raw = self._client.chat.completions.create`），
    grep 仍只命中白名单，测试照绿。S6 问的是「谁能碰 SDK 这个模块」，绕过成本
    因此从「往白名单文件里加一行」抬到「改白名单文件 + 把内部 client 暴露出去」，
    两步都要在 diff 里留痕。

    用 ast.parse 而不是文本匹配：文本会误伤两处真实存在但无关的字符串——
    agent/failures.py 的 `_UPSTREAM_MODULES`（一行模块名白名单，不是 import）与
    config.py 的 `ZHIPU_OPENAI_BASE_URL`（URL 里带 openai）。AST 还顺带覆盖
    `import openai as o` 这种改名。
    """
    violations: list[str] = []
    for relative, path in _backend_files():
        allowed = _IMPORT_ALLOWED.get(relative, set())
        for module in _imported_modules(path):
            family = module.split(".", 1)[0]
            if family in {"openai", "zhipuai"} and family not in allowed:
                violations.append(f"{relative}: import {module}")
    assert violations == [], violations
