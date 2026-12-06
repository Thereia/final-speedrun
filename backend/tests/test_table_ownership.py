"""表归属：**写入口**只能有一个模块。

模块边界要成立，得有两件东西：

1. 依赖方向：跨模块只能依赖对方的 service —— `test_module_boundaries.py` 守住。
2. 数据归属：一张表的**写**只能来自拥有它的模块 —— 这个文件守住。

为什么只卡写、不卡读：读多表是常态（列表页的一列可能来自三张表），硬拆成多次
service 调用只会换来 N+1 和支离破碎的事务边界。写入不同——两个模块都能改同一张表，
就等于这条数据没有主人，改列要同时改两个模块。

台账只许减：新出现一处跨模块写当场红，收口一处就把台账改小。
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from storage.models import Base

BACKEND = Path(__file__).resolve().parents[1]
MODULES = BACKEND / "modules"

WRITE = re.compile(r"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+([a-z_][a-z0-9_]*)\b", re.I)
REAL_TABLES = {table.name for table in Base.metadata.tables.values()}

# 表 → 拥有它的模块。读写都以此为归属依据。
OWNER: dict[str, str] = {
    "files": "files",
    "chunks": "files",
    "page_images": "files",
    "notebook_knowledge_points": "files",
    "knowledge_point_evidence": "files",
    "notebook_knowledge_extractions": "files",
    "notebooks": "notebook",
    "notebook_files": "files",
    "quiz_sets": "quiz",
    "quizzes": "quiz",
    "quiz_set_knowledge_points": "quiz",
    "user_quiz_history": "quiz",
    "exam_questions": "exam",
    "exam_classifications": "exam",
    "exam_page_extractions": "exam",
    "messages": "chat",
    "generation_runs": "chat",
    "users": "auth",
    "app_settings": "settings",
}

# 还没收口的跨模块写：(写方模块, 表) → 允许次数。只许减。
CROSS_WRITE_ALLOWED: dict[tuple[str, str], int] = {
    ("chat", "notebooks"): 1,  # touch_last_message_at，待挪到 chat 的 service 层
    ("exam", "knowledge_point_evidence"): 2,  # 试卷分类写课件证据，待走 FilePointsService
}


def _writes() -> dict[tuple[str, str], list[str]]:
    found: dict[tuple[str, str], list[str]] = {}
    for repo in list(MODULES.glob("*/repository.py")) + list(MODULES.glob("*/*_repository.py")):
        module = repo.relative_to(MODULES).parts[0]
        for node in ast.walk(ast.parse(repo.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            for table in WRITE.findall(node.value):
                table = table.lower()
                if table not in REAL_TABLES:
                    continue
                if OWNER.get(table, module) == module:
                    continue
                where = repo.relative_to(BACKEND).as_posix()
                found.setdefault((module, table), []).append(f"{where}:{node.lineno}")
    return found


def test_cross_module_writes_within_ledger():
    found = _writes()
    problems: list[str] = []
    for edge, hits in sorted(found.items()):
        allowed = CROSS_WRITE_ALLOWED.get(edge, 0)
        if len(hits) > allowed:
            problems.append(
                f"{edge[0]} 写 {edge[1]}：{len(hits)} 处（允许 {allowed}）：" + ", ".join(hits)
            )
    assert not problems, (
        "一张表的写入口只能有一个模块。写方要么改成调拥有方的 service，"
        "要么把这段逻辑挪进拥有方：\n" + "\n".join(problems)
    )


def test_ledger_shrinks_not_grows():
    found = _writes()
    stale = [
        edge
        for edge, allowed in CROSS_WRITE_ALLOWED.items()
        if len(found.get(edge, [])) < allowed
    ]
    assert not stale, f"这些跨模块写已经收口，把台账改小或删掉：{stale}"
