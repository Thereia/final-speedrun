"""embedding 的调用边界：重试、形状校验、以及「同步 SDK 不许阻塞事件循环」。

接缝 = `EmbeddingService` 的方法行为与 `FileIngestionService` 的入库结果，都是外面
能观测的事实：短返时任务失败还是静默丢块、429 能不能自愈、检索会不会卡住整站。

- `test_embed_batch_retries_429_then_succeeds`、`test_embed_batch_does_not_retry_400`
  （**改前红**）：改前 `embed_batch` 零重试、零分类，429 直接冒 SDK 异常（500），
  400 也照抛——业务层拿到的是 httpx/智谱的异常族，不是可读的 503。
- `test_embed_batch_short_return_fails_and_writes_nothing`（**改前红**）：改前
  `zip(chunks, embeddings)` 少返就静默丢尾块，文件照入库、`chunk_count` 还是全量。
- `test_search_does_not_block_the_event_loop`（**改前红**）：改前同步 SDK 调用直接
  跑在协程里，2 秒的 embedding 会让整个事件循环停 2 秒。

一律不打真实网络：embedding 的 SDK 客户端换成按剧本回话的替身。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from zhipuai import APIReachLimitError, APIRequestFailedError

from conftest import BACKEND_ROOT, requires_db, unique_user
from notebook_test_utils import cleanup_user, docx_bytes, fetch_scalar, make_db

DOCX_FIXTURE = BACKEND_ROOT / "tests" / "fixtures" / "os-ch3-scheduling.docx"
EMBEDDINGS_URL = "https://open.bigmodel.cn/api/paas/v4/embeddings"


# --------------------------------------------------------------------------
# 替身
# --------------------------------------------------------------------------


def _status_error(status: int):
    """智谱 SDK 的 HTTP 状态异常：429 是限流，4xx 是请求本身有问题。"""
    request = httpx.Request("POST", EMBEDDINGS_URL)
    response = httpx.Response(status, request=request)
    if status == 429:
        return APIReachLimitError(message="HTTP 429 限流", response=response)
    return APIRequestFailedError(message=f"HTTP {status}", response=response)


class _FakeEmbeddingsAPI:
    """`client.embeddings.create` 的替身：剧本项是异常实例或「返回几条」。"""

    def __init__(self, script: list) -> None:
        self.script = list(script)
        self.calls: list[dict] = []

    def create(self, *, model, input, timeout=None):
        self.calls.append({"model": model, "input": input, "timeout": timeout})
        step = self.script[min(len(self.calls) - 1, len(self.script) - 1)]
        if isinstance(step, BaseException):
            raise step
        # int = 这次回几条向量（用来模拟「少返」）；None = 按入参条数正常返回
        count = len(input) if step is None else int(step)
        data = [
            SimpleNamespace(index=index, embedding=[0.5] * 2048)
            for index in range(count)
        ]
        return SimpleNamespace(data=data)


def _service(monkeypatch, script: list):
    """装一个真正的 EmbeddingService，只把 SDK 客户端换成剧本替身。"""
    import parsers.embedding as module

    api = _FakeEmbeddingsAPI(script)
    monkeypatch.setattr(
        module, "create_zhipu_client", lambda **_kwargs: SimpleNamespace(embeddings=api)
    )
    return module.EmbeddingService(), api


def _patch_backoff(monkeypatch) -> list[float]:
    """把退避 sleep 换成记录器，用例不必真等。

    改前 `llm.policy` 还不存在（也就没有退避），这时什么都不做。
    """
    try:
        from llm import policy
    except ImportError:  # pragma: no cover - 只会在「改前红」那次跑到
        return []
    delays: list[float] = []
    monkeypatch.setattr(policy, "_sleep", delays.append)
    return delays


# --------------------------------------------------------------------------
# 1. 重试与分类（改前红）
# --------------------------------------------------------------------------


@pytest.mark.unit
def test_embed_batch_retries_429_then_succeeds(monkeypatch):
    """429 是暂时性限流：重试两次后成功，结果条数与入参一致。"""
    _patch_backoff(monkeypatch)
    service, api = _service(monkeypatch, [_status_error(429), _status_error(429), None])

    vectors = service.embed_batch(["第一段", "第二段"], deadline_at=time.monotonic() + 10)

    assert len(vectors) == 2
    assert len(api.calls) == 3


@pytest.mark.unit
def test_embed_batch_does_not_retry_400(monkeypatch):
    """4xx（非 429）是请求本身的问题：只发一次，且抛可读的业务异常（503）。"""
    from exceptions import AppException

    _patch_backoff(monkeypatch)
    service, api = _service(monkeypatch, [_status_error(400)])

    with pytest.raises(AppException) as raised:
        service.embed_batch(["第一段"], deadline_at=time.monotonic() + 10)

    assert len(api.calls) == 1
    assert raised.value.status_code == 503
    assert "embedding" in str(raised.value.detail)


@pytest.mark.unit
def test_embed_batch_gives_up_after_three_attempts(monkeypatch):
    """一直 5xx：三次为止（不是无限重试），最后仍是同一个可读异常。"""
    from exceptions import AppException

    delays = _patch_backoff(monkeypatch)
    service, api = _service(monkeypatch, [_status_error(503)])

    with pytest.raises(AppException):
        service.embed_batch(["第一段"], deadline_at=time.monotonic() + 10)

    assert len(api.calls) == 3
    # 两次退避，且都不越过预算（预算给得很宽）
    assert len(delays) == 2


@pytest.mark.unit
def test_embed_text_empty_response_is_an_upstream_error(monkeypatch):
    """单条embedding 回空 data：抛可读的 503，而不是 IndexError（500）。"""
    from exceptions import AppException

    _patch_backoff(monkeypatch)
    service, _api = _service(monkeypatch, [0])

    with pytest.raises(AppException) as raised:
        service.embed_text("一句话", deadline_at=time.monotonic() + 10)

    assert raised.value.status_code == 503


@pytest.mark.unit
def test_embed_batch_short_return_is_reported_with_counts(monkeypatch):
    """少返一条：错误信息里带「几条 vs 期望几条」，否则线上只能靠猜。"""
    from exceptions import AppException

    _patch_backoff(monkeypatch)
    service, _api = _service(monkeypatch, [1])

    with pytest.raises(AppException) as raised:
        service.embed_batch(["第一段", "第二段"], deadline_at=time.monotonic() + 10)

    detail = str(raised.value.detail)
    assert "1" in detail and "2" in detail


# --------------------------------------------------------------------------
# 2. 观测：每次尝试一条、整批一条（预算数字的实测来源）
# --------------------------------------------------------------------------


@pytest.mark.unit
def test_embedding_calls_are_observed(monkeypatch):
    """检索 1 次 + 入库 2 批：每批一条 attempt 记录，整批再加一条 span 记录。

    span 存在的原因：policy 的粒度是「一批」，「整批 120s 够不够」问的是累计耗时，
    只有一个看得到整批起止点的地方能给出这个数。
    """
    from llm import policy

    _patch_backoff(monkeypatch)
    records: list[dict] = []
    policy.set_listener(records.append)
    try:
        service, api = _service(monkeypatch, [None])
        service.embed_text("检索词", deadline_at=time.monotonic() + 10)
        # BATCH_SIZE = 25：50 段正好两批
        service.embed_batch([f"第 {index} 段" for index in range(50)], deadline_at=time.monotonic() + 10)
    finally:
        policy.set_listener(None)

    assert len(api.calls) == 3, "检索 1 次 + 入库 2 批"
    attempts = [r for r in records if r["kind"] == policy.KIND_ATTEMPT]
    spans = [r for r in records if r["kind"] == policy.KIND_SPAN]
    assert len(attempts) == 3
    assert [r["stage"] for r in attempts] == ["embedding"] * 3
    assert len(spans) == 1
    assert spans[0]["attempt"] == 2, "整批记录要写清跨了几批"
    assert all(r["duration_ms"] >= 0 for r in records)
    # 每次请求都带与预算对齐的 timeout（deadline_at 给的是 10s）
    assert all(0 < call["timeout"] <= 10 for call in api.calls)


# --------------------------------------------------------------------------
# 3. 入库：短返 = 任务失败 + 不写文件（改前红）
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_embed_batch_short_return_fails_and_writes_nothing(monkeypatch, tmp_path):
    """入选修课文件时少返一条向量：整个入库失败，库里没有行、盘上没有残留。

    改前：`zip()` 少返即丢尾块，files/chunks 照写，`chunk_count` 还是全量——用户拿到
    「上传成功」，而最后几页永远检索不到。
    """
    from exceptions import AppException
    from parsers.ingestion import FileIngestionService
    from services.file_service import FileService
    from services.notebook_service import NotebookService

    _patch_backoff(monkeypatch)
    if not DOCX_FIXTURE.exists():  # pragma: no cover - 素材缺失
        pytest.skip(f"缺少测试素材 {DOCX_FIXTURE}")

    user = unique_user("t_embed_short")
    store = tmp_path / "store"
    async with make_db() as db:
        try:
            notebook_id = (
                await NotebookService(session_factory=db).create(
                    user_id=user, title="短返"
                )
            )["notebook_id"]

            # 真解析、真入库，只把 embedding 的 SDK 换成「永远少返一条」
            service, api = _service(monkeypatch, [1])
            ingestion = FileIngestionService(embedding_service=service, session_factory=db)
            files = FileService(
                notebook_service=NotebookService(session_factory=db),
                ingestion_service=ingestion,
                session_factory=db,
                file_store_dir=store,
            )

            with pytest.raises(AppException) as raised:
                await files.upload(
                    notebook_id=notebook_id,
                    user_id=user,
                    filename="os-ch3.docx",
                    content=docx_bytes(),
                )

            assert api.calls, "根本没有调 embedding"
            expected = len(api.calls[-1]["input"])
            assert expected > 1, "素材只切出一段，测不出「少返」"
            detail = str(raised.value.detail)
            assert "1" in detail and str(expected) in detail

            assert (
                await fetch_scalar(
                    db,
                    "SELECT COUNT(*) FROM files WHERE user_id = :uid",
                    {"uid": user},
                )
                == 0
            )
            # 盘上不留孤儿文件（FileService 的失败清理）
            assert list(store.iterdir()) == []
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# 4. 检索不阻塞事件循环（改前红）
# --------------------------------------------------------------------------

@pytest.mark.unit
@pytest.mark.asyncio
async def test_search_does_not_block_the_event_loop():
    """embedding 慢 1 秒时，事件循环里排的定时任务必须准点触发。

    改前：同步 SDK 调用直接跑在协程里，定时任务要等它跑完才轮到——对话流式输出、
    健康检查、别的请求全被这一个检索拖住。
    """
    from parsers.ingestion import FileIngestionService

    class _SlowEmbedding:
        def embed_text(self, text, *, deadline_at):
            time.sleep(1.0)  # 同步 SDK 的阻塞调用
            return [0.01] * 8

        def embed_batch(self, texts, *, deadline_at):
            raise AssertionError("检索不该走批量接口")

    class _EmptyStore:
        async def search(self, vector, **kwargs):
            return []

    service = FileIngestionService(
        embedding_service=_SlowEmbedding(), vector_store=_EmptyStore()
    )

    fired_at: list[float] = []
    loop = asyncio.get_running_loop()
    started = time.monotonic()
    # 记录的是「真的触发时刻」，不是排期时刻
    loop.call_later(0.05, lambda: fired_at.append(time.monotonic()))

    rows = await service.search(query="死锁的四个必要条件", notebook_id="nb", user_id="u")
    await asyncio.sleep(0.02)  # 让排队中的回调真的跑起来

    assert rows == []
    assert fired_at, "定时任务根本没跑"
    assert fired_at[0] - started < 0.3, (
        f"定时任务被拖到 {fired_at[0] - started:.2f}s 才跑：embedding 阻塞了事件循环"
    )
