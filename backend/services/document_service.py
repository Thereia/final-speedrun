"""文档用例编排：上传入库、列表读取、语义检索、级联删除。

api/documents.py 只做 HTTP 适配（取参数、注入身份、拼响应）；
「一次上传要做哪几步」「删一篇文档要连带清掉什么」都在这里。

上传和删除都会改变列表内容，因此列表缓存失效逻辑放在本层共用一份，
避免两个端点各写一套 key 拼接、改一处漏一处。
"""

from __future__ import annotations

import json
from pathlib import Path
import uuid

import structlog
from sqlalchemy import text

from cache.keys import DOCS_LIST_KEY, DOCS_LIST_TTL
from exceptions import NotFoundException, PermissionException
from parsers.ingestion import DocumentIngestionService, IngestResult
from storage.database import get_session
from storage.redis_client import get_redis

logger = structlog.get_logger()

# 上传目录（相对后端工作目录）。落盘文件在删除文档时一并清理。
UPLOAD_DIR = Path("./uploads")

# 上传接口接受的格式，与 parsers.ingestion 里注册的解析器保持一致
SUPPORTED_SUFFIXES = {".pdf", ".docx"}


class DocumentService:
    """文档用例编排服务。

    不持有请求对象，也不抛 HTTPException 以外的呈现细节：业务异常统一用
    exceptions.py 的 AppException 家族，由全局异常处理器渲染 envelope。
    """

    def __init__(
        self,
        ingestion_service: DocumentIngestionService | None = None,
        upload_dir: Path | str | None = None,
    ) -> None:
        self.ingestion_service = ingestion_service or DocumentIngestionService()
        self.upload_dir = Path(upload_dir) if upload_dir is not None else UPLOAD_DIR
        self.upload_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # 缓存
    # ------------------------------------------------------------------

    async def invalidate_list_cache(self, user_id: str, category: str | None) -> None:
        """失效某个用户的文档列表缓存。

        list_documents 未传 category 时用 "all" 作 key，所以两个 key 都要删。
        缓存故障不该让已经成功的写操作变成 500，因此只记 warning。
        """
        keys = [DOCS_LIST_KEY.format(user_id=user_id, category="all")]
        if category:
            keys.append(DOCS_LIST_KEY.format(user_id=user_id, category=category))
        try:
            redis = await get_redis()
            for key in keys:
                await redis.delete(key)
        except Exception as exc:
            logger.warning(
                "doc_list_cache_invalidate_failed",
                error=str(exc),
                user_id=user_id,
            )

    # ------------------------------------------------------------------
    # 上传
    # ------------------------------------------------------------------

    async def upload_document(
        self,
        *,
        content: bytes,
        filename: str,
        user_id: str,
        category: str,
    ) -> IngestResult:
        """保存上传文件 → 解析/向量化/入库 → 失效列表缓存。

        文件落盘时用 UUID 命名（避免同名覆盖与路径穿越），展示标题取原始
        文件名的 stem，所以解析器拿不到真实标题也没关系。

        Args:
            content: 文件字节
            filename: 客户端原始文件名（只取 stem 与后缀）
            user_id: 归属人（来自 JWT）
            category: 文档类别（课件/试卷/作业）
        """
        suffix = Path(filename).suffix.lower()
        save_path = self.upload_dir / f"{uuid.uuid4()}{suffix}"

        try:
            save_path.write_bytes(content)

            result = await self.ingestion_service.ingest(
                file_path=str(save_path),
                user_id=user_id,
                category=category,
                extra_metadata={"original_filename": filename},
                title=Path(filename).stem,
            )

            # 新文档入库后列表必变，先失效缓存再返回
            await self.invalidate_list_cache(user_id, category)
        except BaseException:
            # 落盘了但没入库（解析 / Embedding / 写库失败，甚至请求被取消），
            # 别在 uploads/ 里留孤儿文件。CancelledError 不是 Exception，故用 BaseException。
            self._remove_file(save_path)
            raise

        logger.info(
            "document_uploaded",
            document_id=result.document_id,
            chunks=result.chunk_count,
            filename=filename,
        )
        return result

    # ------------------------------------------------------------------
    # 列表 / 检索
    # ------------------------------------------------------------------

    async def list_documents(
        self,
        user_id: str,
        category: str | None = None,
    ) -> dict:
        """列出用户文档（含切片数），按上传时间倒序。

        cache-aside：先读 Redis，未命中再查库并回填。缓存读写失败都降级到直查库，
        缓存只是加速手段，不能因为 Redis 抖动让列表接口 5xx。

        Returns:
            {"documents": [...], "total": n}
        """
        cache_key = DOCS_LIST_KEY.format(user_id=user_id, category=category or "all")
        redis = None
        try:
            redis = await get_redis()
            cached = await redis.get(cache_key)
        except Exception as exc:
            logger.warning(
                "doc_list_cache_read_failed", error=str(exc), user_id=user_id
            )
            cached = None

        if cached:
            try:
                data = json.loads(cached)
                return {"documents": data["documents"], "total": data["total"]}
            except (TypeError, ValueError, KeyError) as exc:
                # 缓存内容损坏（例如旧版本结构）时当作未命中，别让脏数据打挂接口
                logger.warning(
                    "doc_list_cache_corrupted",
                    error=str(exc),
                    user_id=user_id,
                    key=cache_key,
                )

        documents = await self.ingestion_service.list_documents(
            user_id=user_id, category=category
        )
        total = len(documents)

        if redis is not None:
            try:
                await redis.setex(
                    cache_key,
                    DOCS_LIST_TTL,
                    json.dumps(
                        {"documents": documents, "total": total}, ensure_ascii=False
                    ),
                )
            except Exception as exc:
                logger.warning(
                    "doc_list_cache_write_failed", error=str(exc), user_id=user_id
                )

        return {"documents": documents, "total": total}

    async def search(
        self,
        query: str,
        user_id: str,
        limit: int = 5,
    ) -> list[dict]:
        """在用户自己的文档内做向量语义检索。"""
        return await self.ingestion_service.search(query, user_id, limit)

    # ------------------------------------------------------------------
    # 删除
    # ------------------------------------------------------------------

    async def delete_document(self, document_id: str, user_id: str) -> str:
        """级联删除文档：切片 → 文档行 → 落盘文件 → 列表缓存。

        顺序刻意是「先删库、后删文件、再失效缓存」：
        库是事实来源，只有事务提交成功才动文件和缓存；反过来一旦文件删掉而
        事务回滚，就会留下指向空文件的文档行。

        归属判断在服务层：不属于自己的文档 → 403；不存在或已被并发删掉 → 404。
        并发删除同一篇时，后到的请求删不到文档行（rowcount=0），按 404 处理，
        不会抛 500。

        Returns:
            被删除的 document_id（原样返回给调用方拼响应）
        """
        try:
            doc_uuid = uuid.UUID(document_id)
        except (TypeError, ValueError):
            # 非法 id 与「不存在」对调用方是同一件事，不要漏成 500
            raise NotFoundException("文档不存在") from None

        doc = await self._get_document(doc_uuid)
        if doc is None:
            raise NotFoundException("文档不存在")
        if doc["user_id"] != user_id:
            raise PermissionException("无权删除该文档")

        deleted = await self._delete_rows(doc_uuid, user_id)
        if not deleted:
            # 并发删除：另一个请求已经先提交了同一行的删除
            raise NotFoundException("文档不存在")

        self._remove_file(doc["file_path"])
        await self.invalidate_list_cache(user_id, doc["category"])

        logger.info(
            "document_deleted",
            document_id=str(doc_uuid),
            user_id=user_id,
            file_path=doc["file_path"],
        )
        return str(doc_uuid)

    async def _get_document(self, document_id: uuid.UUID) -> dict | None:
        """按 id 取文档元信息；不按用户过滤，越权与不存在由调用方区分。"""
        async with get_session() as session:
            result = await session.execute(
                text(
                    "SELECT id, user_id, category, file_path "
                    "FROM documents WHERE id = :document_id"
                ),
                {"document_id": document_id},
            )
            row = result.mappings().first()
        return dict(row) if row is not None else None

    async def _delete_rows(self, document_id: uuid.UUID, user_id: str) -> bool:
        """同一事务内删切片与文档行，返回是否真的删到了文档行。

        document_chunks.document_id 没有建外键（见 storage/models.py），
        所以级联删除必须显式做，不能指望 ON DELETE CASCADE。
        """
        async with get_session() as session:
            await session.execute(
                text(
                    "DELETE FROM document_chunks "
                    "WHERE document_id = :document_id AND user_id = :user_id"
                ),
                {"document_id": document_id, "user_id": user_id},
            )
            result = await session.execute(
                text(
                    "DELETE FROM documents "
                    "WHERE id = :document_id AND user_id = :user_id"
                ),
                {"document_id": document_id, "user_id": user_id},
            )
            return result.rowcount > 0

    # ------------------------------------------------------------------
    # 落盘文件
    # ------------------------------------------------------------------

    def _remove_file(self, file_path: str | Path | None) -> None:
        """删除 uploads/ 下的落盘文件；不存在或删不掉都只记日志。

        只删上传目录内的文件：file_path 来自数据库，万一被写坏成任意路径，
        也不该让一个删除接口变成任意文件删除器。
        """
        if not file_path:
            return

        target = Path(file_path)
        try:
            upload_root = self.upload_dir.resolve()
            resolved = target.resolve()
            if not resolved.is_relative_to(upload_root):
                logger.warning(
                    "document_file_outside_upload_dir",
                    file_path=str(target),
                    upload_dir=str(upload_root),
                )
                return
            if resolved.is_file():
                resolved.unlink()
                logger.info("document_file_removed", file_path=str(resolved))
        except OSError as exc:
            # 文件系统抖动不该让已经成功的删除变成 500，留日志人工排查
            logger.warning(
                "document_file_remove_failed",
                file_path=str(target),
                error=str(exc),
            )


# 进程级单例：无状态，HTTP 层直接复用
document_service = DocumentService()
