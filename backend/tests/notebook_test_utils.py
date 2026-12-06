"""新模型（notebooks / files / chunks）测试的共用夹具。

不是 pytest 测试文件（文件名不带 test_），不会被收集。
这里刻意用真实 PostgreSQL：去重靠唯一约束、引用计数靠 SQL 计数，
用假 session 顶替会把被测语义一起顶掉。

用法：
    from notebook_test_utils import db_available, make_db, make_client, ...

数据库不可达时由各测试模块的 pytestmark 统一 skip。
"""

from __future__ import annotations

from contextlib import asynccontextmanager

# BACKEND_ROOT / FakeRedis / db_available / headers_for / make_db / requires_db /
# unique_user 的唯一实现都在 conftest.py（进程级引导也在那里：导入它就完成了
# chdir + sys.path + 默认环境变量）。这里只做 re-export，所以
# `from notebook_test_utils import make_db` 这类老导入照旧可用。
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
    """替换真实 embedding API，并记录调用次数用于「去重不重算」断言。

    `deadline_at` 是客户端契约里的必填预算（parsers/embedding.py）；替身收下它并
    丢掉，既证明调用方真的传了，也让签名与真实现保持一致。
    """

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
    """等后台判卷任务落地（Q5c）。

    提交不再等判卷：响应里只有 `judge_status='pending'`，结论由后台任务写库。
    这个函数就是「等它写完」的**确定性**做法——`wait_judge_tasks()` 等到每个在途
    任务真的结束，返回时该写的都写完了，所以断言不靠轮询（轮询才 flaky）。

    **不能用 `drain_judge_tasks()`**：那个是关停用的，会先 `cancel()`——取消一个还没
    被调度的任务等于一次都没判，那一行就停在 pending。

    用例要断言「判卷还没落地」的形状（pending 可见、任务在飞）时**不要**调它。
    """
    from modules.quiz.scheduler import wait_judge_tasks

    remaining = await wait_judge_tasks()
    assert remaining == 0, f"还有 {remaining} 个判卷任务没结束（桩卡住了？）"


async def settle_latest_row(session_factory, user_id: str, quiz_id) -> dict:
    """那道题最新一条作答的判卷结论（提交响应里已经没有它了，Q5c）。

    `quiz_id` 是 uuid 列：asyncpg 只认 `uuid.UUID`，传字符串会报类型错，所以这里
    统一转一次（用例里两者都有人传）。
    """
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
    """清掉某测试用户在新模型里的全部数据。

    旧表（documents / document_chunks）已被迁移 002 删除，但迁移测试会临时建回
    来造数据，所以这里按「表在才删」处理，不做硬假设。
    """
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
        # 页图（S2）：外键带 CASCADE，但显式删不依赖建表时的 DDL
        "DELETE FROM page_images WHERE file_id IN "
        "(SELECT id FROM files WHERE user_id = :uid)",
        "DELETE FROM files WHERE user_id = :uid",
        "DELETE FROM notebooks WHERE user_id = :uid",
    ]
    async with session_factory() as session:
        for sql in statements:
            await session.execute(text(sql), {"uid": user_id})

        # 迁移测试可能会把旧表建回来（见 tests/test_migrations_legacy.py 的造数逻辑）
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
    # 详情接口会在返回后叫一声偏好复盘：默认调度器会连全局引擎，换成替身
    from chat_test_utils import FakePreferenceStore, FakeReviewScheduler

    monkeypatch.setattr(notebooks_module, "scheduler", FakeReviewScheduler())
    monkeypatch.setattr(chat_module, "preferences", FakePreferenceStore())
    monkeypatch.setattr(chat_module, "scheduler", FakeReviewScheduler())
    monkeypatch.setattr(files_module, "file_service", file_service)
    # 对话：归属校验与消息读写在同一个测试库上；图保持默认（越权用例在开流前就 404）
    monkeypatch.setattr(chat_module, "notebooks", notebook_service)
    monkeypatch.setattr(
        chat_module, "repository", ChatRepository(session_factory=session_factory)
    )
    # 题目集：提交/历史/套卡都走测试库，否则会连全局引擎（连接绑在别的 event loop 上）
    # 两个路由模块各自 import 了 `quiz_submission_service`：提交在 api/quizzes，重判在
    # api/quiz_sets。只换一处，另一处仍连全局引擎，打过去就是「Event loop is closed」。
    for module in (quizzes_module, quiz_sets_module):
        monkeypatch.setattr(
            module,
            "quiz_submission_service",
            QuizSubmissionService(session_factory=session_factory),
            raising=False,
        )
    # 两个路由模块各自 import 了 quiz_set_service 这个名字，两处都要换：
    # 只换一处，另一处仍连全局引擎，下一条用例就会撞「Event loop is closed」
    for module in (quizzes_module, quiz_sets_module):
        monkeypatch.setattr(
            module,
            "quiz_set_service",
            QuizSetService(session_factory=session_factory),
            raising=False,
        )
    # 出题接口在落库前要校验 file_ids（查 notebook_files / chunks），同样得走测试库
    monkeypatch.setattr(
        quiz_sets_module,
        "quiz_generation_service",
        QuizGenerationService(session_factory=session_factory),
        raising=False,
    )

    # 鉴权（黑名单查询）与限流都要 Redis；测试里用内存替身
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
    """测试用 DOCX（真实解析，约 3 个切片；embedding 已被 stub 掉）。"""
    return (BACKEND_ROOT / "tests" / "fixtures" / "os-ch3-scheduling.docx").read_bytes()
