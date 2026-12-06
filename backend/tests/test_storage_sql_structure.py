"""结构护栏：SQL 只许住在 ``storage/``。

这条用例守的是「service 里没有 SQL」这个契约本身，不是某一条 SQL 的正确性。
它只减不增：``ALLOWED`` 里的数字是待搬的欠账，搬完一个文件就把那一行删掉。
新代码在 ``services/`` 里写 SQL 会当场红，不需要谁记得这条规矩。

为什么用 AST 而不是 grep：注释和文档字符串里到处都是 ``SELECT``、``UPDATE``
这样的词（本仓库尤其多），正则会把它们全算成 SQL，白名单就没法收敛。AST 只看
字符串常量与 f-string 的静态片段，数量稳定，能被当成欠账台账。

扫描范围不含 ``storage/``（那是 SQL 该在的地方）、``migrations/``（一次性脚本）、
``scripts/``（证据脚本）与 ``tests/``。
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]

# 扫描根目录（相对 backend/）
SCOPED_DIRS = ("modules", "services", "workers", "parsers", "preferences", "api", "tools", "agent")

# 一条语句至少长这样才算 SQL；避免把 "UPDATE 了状态" 这种散文算进来
_SQL = re.compile(
    r"\b(SELECT\s.+\sFROM|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM)\b",
    re.S | re.I,
)

# 欠账台账：文件名 -> 当前允许出现的 SQL 字符串条数。
# 只许减。搬完一个文件，把那一行删掉；数字变大 = 有人又往 service 里写了 SQL。
ALLOWED: dict[str, int] = {}

def _is_repository(path: Path) -> bool:
    """仓库层就是 SQL 该住的地方。

    这些文件原本在 `storage/` 下，按模块纵切之后搬进了 `modules/<域>/repository.py`；
    规则没变，变的只是路径。
    """
    return path.stem == "repository" or path.stem.endswith("_repository")



def _sql_strings(source: str) -> list[tuple[int, str]]:
    """返回 [(行号, 首个 SQL 关键字所在的片段)]。"""
    hits: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        text = None
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value
        elif isinstance(node, ast.JoinedStr):
            text = "".join(
                v.value for v in node.values
                if isinstance(v, ast.Constant) and isinstance(v.value, str)
            )
        if text is not None and _SQL.search(text):
            hits.append((node.lineno, text.strip().splitlines()[0][:60]))
    return hits


def _scan() -> dict[str, list[tuple[int, str]]]:
    found: dict[str, list[tuple[int, str]]] = {}
    for sub in SCOPED_DIRS:
        directory = BACKEND_ROOT / sub
        if not directory.exists():
            continue
        for path in sorted(directory.rglob("*.py")):
            if "__pycache__" in path.parts or _is_repository(path):
                continue
            hits = _sql_strings(path.read_text(encoding="utf-8"))
            if hits:
                found[path.relative_to(BACKEND_ROOT).as_posix()] = hits
    return found


def test_no_sql_outside_storage():
    """任何文件出现的 SQL 条数不得超过台账；台账外的文件必须为 0。"""
    found = _scan()
    problems: list[str] = []
    for rel, hits in found.items():
        allowance = ALLOWED.get(rel, 0)
        if len(hits) > allowance:
            problems.append(
                f"{rel}: 出现 {len(hits)} 条 SQL，台账允许 {allowance} 条；"
                f"第 {hits[allowance][0]} 行起是新增的"
            )
    assert not problems, "SQL 必须搬进 storage/：\n" + "\n".join(problems)


def test_allowlist_has_no_stale_entries():
    """台账里不该留已经不存在的文件或已经搬空的文件，否则数字会变成假账。"""
    found = _scan()
    stale = [
        rel for rel, allowance in ALLOWED.items()
        if not (BACKEND_ROOT / rel).exists() or len(found.get(rel, [])) == 0
    ]
    assert not stale, f"台账里这些条目已经搬空或文件不存在，删掉它们：{stale}"


def test_storage_does_not_import_services():
    """仓库层不许反向依赖业务层，否则方言片段会被业务概念牵着走，也造出循环导入。"""
    offenders: list[str] = []
    for path in (BACKEND_ROOT / "storage").rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        source = path.read_text(encoding="utf-8")
        if re.search(r"^\s*(from\s+services|import\s+services)\b", source, re.M):
            offenders.append(path.relative_to(BACKEND_ROOT).as_posix())
    assert not offenders, f"storage 不许 import services：{offenders}"


def test_dialect_is_only_imported_by_storage():
    """方言片段只许仓库层用；业务层 import 它等于又把方言知识放回了 service。"""
    offenders: list[str] = []
    for sub in SCOPED_DIRS:
        directory = BACKEND_ROOT / sub
        if not directory.exists():
            continue
        for path in directory.rglob("*.py"):
            if "__pycache__" in path.parts or _is_repository(path):
                continue
            source = path.read_text(encoding="utf-8")
            if "storage.dialect" in source or "storage import dialect" in source:
                offenders.append(path.relative_to(BACKEND_ROOT).as_posix())
    assert not offenders, f"业务层不许 import 方言片段：{offenders}"
