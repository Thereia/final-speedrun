"""向量检索与试卷读取的存储端口。

两种库各一个实现，**导入时**按当前数据库选一个：
- ``pg.py``：线上，排序交给 pgvector 的 ``<=>``；
- ``local.py``：本地 SQLite，把候选读出来用 numpy 算余弦。

两个实现的返回字段与 ``score`` 含义一致，上层感觉不到换了实现。
``common.py`` 放两种实现共用的两个方法（列试卷、按名字读原文）。

选择在导入时完成，运行期没有判断。测试里要临时切：改配置后
``importlib.reload(storage.vector_store)``（见 ``tests/dialect_test_utils.py``）。
"""

from __future__ import annotations

from typing import Protocol

from config import get_settings
from storage.database import get_session
from storage.dialect import POSTGRES, SQLITE
from storage.vector_store.common import SqlVectorStore
from storage.vector_store.local import LocalVectorStore
from storage.vector_store.pg import PgVectorStore


class VectorStore(Protocol):
    """检索端口：搜索课件切片、列试卷、按展示名读试卷原文。"""

    async def search(
        self,
        query_vector: list[float],
        notebook_id: str,
        user_id: str,
        limit: int = 5,
        file_ids: list[str] | None = None,
        query_text: str | None = None,
    ) -> list[dict]:
        """在指定笔记本内检索（只含启用课件）。

        `query_text` 非空时多跑一条关键词腿（BM25）并与向量路做 RRF 融合：
        顺序由融合决定，`score` 仍是余弦相似度。为 None 时行为与改造前一致。
        """
        ...

    async def list_exam_files(
        self,
        notebook_id: str,
        user_id: str,
        file_ids: list[str] | None = None,
    ) -> list[dict]:
        """本笔记本里可读取的试卷/作业列表（只列启用的；可按 file_ids 限定）。"""
        ...

    async def read_document(
        self,
        notebook_id: str,
        user_id: str,
        name: str,
        page_start: int | None = None,
        page_end: int | None = None,
    ) -> str:
        """按展示名读取试卷原文；可选页码范围，返回带页标的纯文本。"""
        ...


def _pick() -> str:
    url = get_settings().database_url
    return SQLITE if url.startswith("sqlite") else POSTGRES


IMPL = _pick()

_DEFAULT = LocalVectorStore if IMPL == SQLITE else PgVectorStore


def build_vector_store(session_factory=get_session) -> VectorStore:
    """按当前数据库选实现。**全仓唯一**的向量实现选择点。"""
    return _DEFAULT(session_factory)


__all__ = [
    "VectorStore",
    "SqlVectorStore",
    "PgVectorStore",
    "LocalVectorStore",
    "build_vector_store",
    "IMPL",
]
