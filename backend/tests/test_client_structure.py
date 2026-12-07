
from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

from infra.llm.chat import ChatClient
from parsers.embedding import EmbeddingService

pytestmark = pytest.mark.unit

BACKEND_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_ROOT.parent

_ALLOWED = {
    "backend/infra/llm/chat.py": "客户端自身：唯一允许碰 openai SDK 的地方",
    "backend/config.py": "装配层：唯一允许构造 SDK 客户端的地方",
    "backend/parsers/embedding.py": "embedding 客户端自身",
}

_IMPORT_ALLOWED = {
    "backend/infra/llm/chat.py": {"openai"},
    "backend/config.py": {"zhipuai"},
    "backend/infra/llm/policy.py": {"openai", "zhipuai"},
}

_POLICY_ALLOWED_DIRS = ("backend/infra/llm/",)
_POLICY_ALLOWED_FILES = {"backend/parsers/embedding.py"}

_SDK_PATTERNS = {
    "S1 直调 chat.completions": ".chat.completions.create(",
    "S2 直调 embeddings": ".embeddings.create(",
    "S3 构造 SDK 客户端": ("ZhipuAI(", "OpenAI("),
}

_BUDGET_METHODS = [
    (ChatClient, "text"),
    (ChatClient, "text_with_finish_reason"),
    (ChatClient, "json"),
    (ChatClient, "stream_with_tools"),
    (EmbeddingService, "embed_text"),
    (EmbeddingService, "embed_batch"),
]


def _backend_files() -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    for path in sorted(BACKEND_ROOT.rglob("*.py")):
        parts = set(path.parts)
        if parts & {".venv", "tests", "__pycache__", "node_modules"}:
            continue
        found.append((path.relative_to(REPO_ROOT).as_posix(), path))
    return found


def _hits(patterns) -> list[str]:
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
    assert len(_ALLOWED) <= 3, f"扫描豁免变多了：{sorted(_ALLOWED)}"
    assert len(_IMPORT_ALLOWED) <= 3, f"import 豁免变多了：{sorted(_IMPORT_ALLOWED)}"
    for entry, reason in _ALLOWED.items():
        assert reason.strip(), f"{entry} 没有写理由"
    assert not any(
        entry.startswith("backend/scripts/") for entry in _ALLOWED
    ), "scripts/ 永远不进白名单：脚本与业务代码用同一套出口"


def test_s1_no_direct_chat_completions_calls():
    assert _hits(_SDK_PATTERNS["S1 直调 chat.completions"]) == []


def test_s2_no_direct_embeddings_calls():
    assert _hits(_SDK_PATTERNS["S2 直调 embeddings"]) == []


def test_s3_no_raw_sdk_client_construction():
    assert _hits(_SDK_PATTERNS["S3 构造 SDK 客户端"]) == []


def _policy_binders() -> list[str]:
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
            ) or (module == "infra.llm" and "policy" in names)
            if binds_policy:
                found.append(f"{relative}: import {module} {names}")
    return found


def test_s4_policy_is_only_bound_by_the_clients():
    offenders = [
        entry
        for entry in _policy_binders()
        if not entry.startswith(_POLICY_ALLOWED_DIRS)
        and entry.split(":", 1)[0] not in _POLICY_ALLOWED_FILES
    ]
    assert offenders == [], offenders


def test_s5_every_model_call_method_takes_a_budget():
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
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.append(node.module)
    return modules


def test_s6_only_the_clients_import_the_sdk():
    violations: list[str] = []
    for relative, path in _backend_files():
        allowed = _IMPORT_ALLOWED.get(relative, set())
        for module in _imported_modules(path):
            family = module.split(".", 1)[0]
            if family in {"openai", "zhipuai"} and family not in allowed:
                violations.append(f"{relative}: import {module}")
    assert violations == [], violations
