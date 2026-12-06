
from __future__ import annotations

from contextlib import asynccontextmanager

from conftest import (  # noqa: F401
    BACKEND_ROOT,
    FakeRedis,
    db_available,
    headers_for,
    make_db,
    requires_db,
    unique_user,
)


class StubEmbedding:

    def __init__(self) -> None:
        self.batch_calls = 0
        self.text_calls = 0

    def embed_batch(self, texts, *, deadline_at=None):
        self.batch_calls += 1
        return [[0.01] * 2048 for _ in texts]

    def embed_text(self, text, *, deadline_at=None):
        self.text_calls += 1
        return [0.01] * 2048


async def fetch_all(session_factory, sql: str, params: dict | None = None):
    from sqlalchemy import text

    async with session_factory() as session:
        return (await session.execute(text(sql), params or {})).mappings().all()


async def settle_judge() -> None:
    from modules.quiz.scheduler import wait_judge_tasks

    remaining = await wait_judge_tasks()
    assert remaining == 0, f"还有 {remaining} 个判卷任务没结束（桩卡住了？）"


async def settle_latest_row(session_factory, user_id: str, quiz_id) -> dict:
    import uuid as uuid_module

    from sqlalchemy import text

    qid = quiz_id if isinstance(quiz_id, uuid_module.UUID) else uuid_module.UUID(str(quiz_id))
    async with session_factory() as session:
        row = (
            await session.execute(
                text(
                    """
                    SELECT is_correct, judge_status, judge_verdict, judge_reason
                      FROM user_quiz_history
                     WHERE user_id = :uid AND quiz_id = :qid
                     ORDER BY created_at DESC, attempt_number DESC
                     LIMIT 1
                    """
                ),
                {"uid": user_id, "qid": qid},
            )
        ).mappings().first()
    return dict(row) if row is not None else {}


async def fetch_scalar(session_factory, sql: str, params: dict | None = None):
    from sqlalchemy import text

    async with session_factory() as session:
        return (await session.execute(text(sql), params or {})).scalar_one()


async def execute(session_factory, sql: str, params: dict | None = None):
    from sqlalchemy import text

    async with session_factory() as session:
        return await session.execute(text(sql), params or {})


async def cleanup_user(session_factory, user_id: str) -> None:
    from sqlalchemy import text

    statements = [
        "DELETE FROM messages WHERE notebook_id IN "
        "(SELECT id FROM notebooks WHERE user_id = :uid)",
        "DELETE FROM generation_runs WHERE notebook_id IN "
        "(SELECT id FROM notebooks WHERE user_id = :uid)",
        "DELETE FROM notebook_files WHERE notebook_id IN "
        "(SELECT id FROM notebooks WHERE user_id = :uid)",
        "DELETE FROM chunks WHERE file_id IN "
        "(SELECT id FROM files WHERE user_id = :uid)",
        "DELETE FROM page_images WHERE file_id IN "
        "(SELECT id FROM files WHERE user_id = :uid)",
        "DELETE FROM files WHERE user_id = :uid",
        "DELETE FROM notebooks WHERE user_id = :uid",
    ]
    async with session_factory() as session:
        for sql in statements:
            await session.execute(text(sql), {"uid": user_id})

        for table, column in (("document_chunks", "user_id"), ("documents", "user_id")):
            exists = (
                await session.execute(text("SELECT to_regclass(:name)"), {"name": table})
            ).scalar()
            if exists is not None:
                await session.execute(
                    text(f"DELETE FROM {table} WHERE {column} = :uid"), {"uid": user_id}
                )


@asynccontextmanager
async def make_client(monkeypatch, session_factory, file_store_dir, stub=None):
    """构造注入测试 session/存储的 API 客户端，并替换路由里的服务单例。

    三个模块的单例都要换：notebooks（笔记本 CRUD）、files（上传/原文）、chat
    （对话与历史）。只换前两个的话，打对话接口会用到全局引擎——那条连接绑在
    别的 event loop 上，换用例就 "Event loop is closed"。
    """
    from parsers.ingestion import FileIngestionService
    from modules.chat.service import ChatRepository
    from modules.files.service import FileService
    from modules.notebook.service import NotebookService
    from modules.quiz.generation import QuizGenerationService
    from modules.quiz.set_service import QuizSetService
    from modules.quiz.submission import QuizSubmissionService

    from modules.chat import api as chat_module
    from modules.files import api as files_module
    from modules.notebook import api as notebooks_module
    from modules.quiz import api_sets as quiz_sets_module
    from modules.quiz import api_quizzes as quizzes_module
    from main import app

    stub = stub or StubEmbedding()

    notebook_service = NotebookService(
        session_factory=session_factory, file_store_dir=file_store_dir
    )
    ingestion_service = FileIngestionService(
        embedding_service=stub, session_factory=session_factory
    )
    file_service = FileService(
        notebook_service=notebook_service,
        ingestion_service=ingestion_service,
        session_factory=session_factory,
        file_store_dir=file_store_dir,
    )

    monkeypatch.setattr(notebooks_module, "notebook_service", notebook_service)
    from chat_test_utils import FakePreferenceStore, FakeReviewScheduler

    monkeypatch.setattr(notebooks_module, "scheduler", FakeReviewScheduler())
    monkeypatch.setattr(chat_module, "preferences", FakePreferenceStore())
    monkeypatch.setattr(chat_module, "scheduler", FakeReviewScheduler())
    monkeypatch.setattr(files_module, "file_service", file_service)
    monkeypatch.setattr(chat_module, "notebooks", notebook_service)
    monkeypatch.setattr(
        chat_module, "repository", ChatRepository(session_factory=session_factory)
    )
    for module in (quizzes_module, quiz_sets_module):
        monkeypatch.setattr(
            module,
            "quiz_submission_service",
            QuizSubmissionService(session_factory=session_factory),
            raising=False,
        )
    for module in (quizzes_module, quiz_sets_module):
        monkeypatch.setattr(
            module,
            "quiz_set_service",
            QuizSetService(session_factory=session_factory),
            raising=False,
        )
    monkeypatch.setattr(
        quiz_sets_module,
        "quiz_generation_service",
        QuizGenerationService(session_factory=session_factory),
        raising=False,
    )

    from storage import redis_client as redis_module

    monkeypatch.setattr(redis_module, "redis_client", FakeRedis())

    from httpx import ASGITransport, AsyncClient

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, notebook_service, file_service, stub


@asynccontextmanager
async def make_services(monkeypatch, session_factory, file_store_dir, stub=None):
    """不经过 HTTP 的纯服务夹具（dedup / 引用计数测试更直接）。"""
    from parsers.ingestion import FileIngestionService
    from modules.files.service import FileService
    from modules.notebook.service import NotebookService

    stub = stub or StubEmbedding()
    notebook_service = NotebookService(
        session_factory=session_factory, file_store_dir=file_store_dir
    )
    file_service = FileService(
        notebook_service=notebook_service,
        ingestion_service=FileIngestionService(
            embedding_service=stub, session_factory=session_factory
        ),
        session_factory=session_factory,
        file_store_dir=file_store_dir,
    )
    yield notebook_service, file_service, stub


def docx_bytes() -> bytes:
    return (BACKEND_ROOT / "tests" / "fixtures" / "os-ch3-scheduling.docx").read_bytes()
