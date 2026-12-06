"""模块边界：A 模块不许直接 import B 模块的仓库层。

仓库层是模块的**私有数据入口**。跨模块读表必须走对方的 service，否则改一次表结构
要同时改两个模块，「模块化」就只剩目录好看。

台账只许减：新加一处越界当场红，数字变小是正常的（说明又收口了一处）。
"""

from __future__ import annotations

import ast
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
MODULES = BACKEND / "modules"

# (源模块, 目标模块) → 当前允许的越界次数。只许改小。
CROSS_MODULE_REPOSITORY: dict[tuple[str, str], int] = {
    ("files", "notebook"): 1,
    ("quiz", "chat"): 1,
    ("quiz", "files"): 2,
}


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
                # `from modules.files import repository` 这种按属性导入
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
    """台账里留着一个已经收口的条目，数字就成了假账。"""
    found = _violations()
    stale = [edge for edge, allowed in CROSS_MODULE_REPOSITORY.items() if len(found.get(edge, [])) < allowed]
    assert not stale, f"这些越界已经收口，把台账里的数字改小或删掉：{stale}"
