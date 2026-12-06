
from __future__ import annotations

import ast
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
MODULES = BACKEND / "modules"

CROSS_MODULE_REPOSITORY: dict[tuple[str, str], int] = {}


def _is_repository(segment: str) -> bool:
    return segment == "repository" or segment.endswith("_repository")


def _violations() -> dict[tuple[str, str], list[str]]:
    found: dict[tuple[str, str], list[str]] = {}
    for path in sorted(MODULES.rglob("*.py")):
        if path.name == "__init__.py" or "__pycache__" in path.parts:
            continue
        parts = path.relative_to(MODULES).parts
        if len(parts) < 2:
            continue
        mine = parts[0]
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            targets: list[str] = []
            if isinstance(node, ast.ImportFrom) and node.module:
                targets.append(node.module)
                if node.module == "modules" or node.module.count(".") == 1:
                    for alias in node.names:
                        targets.append(f"{node.module}.{alias.name}")
            elif isinstance(node, ast.Import):
                targets.extend(alias.name for alias in node.names)
            for target in targets:
                bits = target.split(".")
                if len(bits) < 3 or bits[0] != "modules":
                    continue
                other = bits[1]
                if other == mine or not any(_is_repository(bit) for bit in bits[2:]):
                    continue
                where = path.relative_to(BACKEND).as_posix()
                found.setdefault((mine, other), []).append(f"{where}:{node.lineno}")
    return found


def test_cross_module_repository_imports_within_ledger():
    found = _violations()
    problems: list[str] = []
    for edge, hits in sorted(found.items()):
        allowed = CROSS_MODULE_REPOSITORY.get(edge, 0)
        if len(hits) > allowed:
            problems.append(f"{edge[0]} → {edge[1]}：{len(hits)} 处（允许 {allowed}）：" + ", ".join(hits))
    assert not problems, (
        "跨模块直接用对方仓库层。要么调对方的 service，要么把这段读逻辑挪进拥有该表的模块：\n"
        + "\n".join(problems)
    )


def test_ledger_has_no_stale_entries():
    found = _violations()
    stale = [edge for edge, allowed in CROSS_MODULE_REPOSITORY.items() if len(found.get(edge, [])) < allowed]
    assert not stale, f"这些越界已经收口，把台账里的数字改小或删掉：{stale}"
