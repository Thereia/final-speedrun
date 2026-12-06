"""表归属：一张表的写入口应当只有一个模块。

模块边界靠两件事成立：**依赖方向**（只能依赖对方的 service，已由
`test_module_boundaries.py` 守住）和**数据归属**（每张表只有一个模块的仓库层碰它）。

后者现在还没做到：13 张表被多个模块的仓库层同时读写。这里先把它**冻住**——
已有的一对多登记在台账里，**新出现的多归属当场红**。这样改一处少一处，
不会一边收口一边又长出新的跨模块写。

归属地图与收口顺序见 `docs/archive/spec-table-ownership.md`。
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from storage.models import Base

BACKEND = Path(__file__).resolve().parents[1]
MODULES = BACKEND / "modules"

TABLE_REF = re.compile(r"\b(?:FROM|INTO|JOIN|UPDATE|DELETE\s+FROM)\s+([a-z_][a-z0-9_]*)\b", re.I)
REAL_TABLES = {table.name for table in Base.metadata.tables.values()}

# 表名 → 当前共有它的模块。只许变短（收口到单模块后删掉这一行）。
MULTI_OWNED: dict[str, set[str]] = {
    "chunks": {"files", "notebook"},
    "exam_classifications": {"exam", "notebook"},
    "exam_questions": {"exam", "notebook"},
    "files": {"chat", "exam", "files", "notebook"},
    "knowledge_point_evidence": {"exam", "files"},
    "messages": {"chat", "notebook"},
    "notebook_files": {"chat", "exam", "files", "notebook"},
    "notebooks": {"chat", "files", "notebook"},
    "notebook_knowledge_points": {"exam", "files"},
    "quiz_set_knowledge_points": {"files", "quiz"},
    "quiz_sets": {"files", "quiz"},
    "quizzes": {"files", "quiz"},
    "user_quiz_history": {"files", "quiz"},
}


def _sql_table_refs(path: Path) -> set[str]:
    """一个仓库文件里，SQL 字符串提到过哪些真实表名。"""
    found: set[str] = set()
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            for table in TABLE_REF.findall(node.value):
                if table.lower() in REAL_TABLES:
                    found.add(table.lower())
    return found


def _owners() -> dict[str, set[str]]:
    owners: dict[str, set[str]] = {}
    for repo in list(MODULES.glob("*/repository.py")) + list(MODULES.glob("*/*_repository.py")):
        module = repo.relative_to(MODULES).parts[0]
        for table in _sql_table_refs(repo):
            owners.setdefault(table, set()).add(module)
    return owners


def test_no_new_multi_owned_tables():
    """新表一出生就该有唯一主人；把新出现的多归属当红。"""
    owners = _owners()
    problems = [
        f"{table}: {','.join(sorted(mods))}"
        for table, mods in owners.items()
        if len(mods) > 1 and table not in MULTI_OWNED
    ]
    assert not problems, (
        "这些表被多个模块的仓库层同时读写。一张表只能有一个写入口，"
        "别家要读就走它的 service：\n" + "\n".join(problems)
    )


def test_ledger_shrinks_not_grows():
    """台账里的模块集合只能变小：某一处收口之后要把对应模块删掉。"""
    owners = _owners()
    problems: list[str] = []
    for table, registered in MULTI_OWNED.items():
        current = owners.get(table, set())
        if current != registered:
            problems.append(f"{table}: 台账 {sorted(registered)} / 实际 {sorted(current)}")
    assert not problems, "台账与实况不一致，收口一处就更新一行：\n" + "\n".join(problems)
