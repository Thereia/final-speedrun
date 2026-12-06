
from __future__ import annotations

import ast
import re
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]

SCOPED_DIRS = ("modules", "services", "workers", "parsers", "preferences", "api", "tools", "agent")

_SQL = re.compile(
    r"\b(SELECT\s.+\sFROM|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM)\b",
    re.S | re.I,
)

ALLOWED: dict[str, int] = {}

def _is_repository(path: Path) -> bool:
    return path.stem == "repository" or path.stem.endswith("_repository")



def _sql_strings(source: str) -> list[tuple[int, str]]:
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
    found = _scan()
    stale = [
        rel for rel, allowance in ALLOWED.items()
        if not (BACKEND_ROOT / rel).exists() or len(found.get(rel, [])) == 0
    ]
    assert not stale, f"台账里这些条目已经搬空或文件不存在，删掉它们：{stale}"


def test_storage_does_not_import_services():
    offenders: list[str] = []
    for path in (BACKEND_ROOT / "storage").rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        source = path.read_text(encoding="utf-8")
        if re.search(r"^\s*(from\s+services|import\s+services)\b", source, re.M):
            offenders.append(path.relative_to(BACKEND_ROOT).as_posix())
    assert not offenders, f"storage 不许 import services：{offenders}"


def test_dialect_is_only_imported_by_storage():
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
