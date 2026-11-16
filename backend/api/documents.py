import json
from pathlib import Path
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel
import structlog

from auth.dependencies import get_current_user
from cache.keys import DOCS_LIST_KEY, DOCS_LIST_TTL
from parsers.ingestion import DocumentIngestionService
from storage.redis_client import get_redis

logger = structlog.get_logger()
router = APIRouter(prefix="/documents", tags=["documents"])
ingestion_service = DocumentIngestionService()

# 上传目录
UPLOAD_DIR = Path("./uploads")
UPLOAD_DIR.mkdir(exist_ok=True)


async def _invalidate_list_cache(current_user: str, category: str | None) -> None:
    """上传成功后失效文档列表缓存。

    list_documents 未传 category 时用 "all" 作 key，所以这里两个 key 都要删。
    缓存故障不该让已经成功的上传变成 500，因此只记 warning。
    """
    keys = [DOCS_LIST_KEY.format(user_id=current_user, category="all")]
    if category:
        keys.append(DOCS_LIST_KEY.format(user_id=current_user, category=category))
    try:
        redis = await get_redis()
        for key in keys:
            await redis.delete(key)
    except Exception as exc:
        logger.warning(
            "doc_list_cache_invalidate_failed",
            error=str(exc),
            user_id=current_user,
        )


class UploadResponse(BaseModel):
    document_id: str
    title: str
    chunks: int


class DocumentItem(BaseModel):
    document_id: str
    title: str
    category: str | None = None
    doc_type: str
    chunk_count: int
    created_at: str | None = None


class DocumentListResponse(BaseModel):
    documents: list[DocumentItem]
    total: int


@router.post("/upload", response_model=UploadResponse)
async def upload_document(
    file: UploadFile = File(...),
    category: str = "课件",
    current_user: str = Depends(get_current_user),
):
    """
    上传课程文档（PDF/DOCX），自动解析并入库。

    归属人取自 JWT（current_user），不接受客户端传 user_id。

    Args:
        file: 文档文件
        category: 文档类别（课件/试卷/作业）
    """
    # 检查文件类型
    suffix = Path(file.filename).suffix.lower()
    if suffix not in [".pdf", ".docx"]:
        raise HTTPException(status_code=400, detail="只支持 PDF 和 DOCX 格式")

    # 保存文件
    file_id = str(uuid.uuid4())
    save_path = UPLOAD_DIR / f"{file_id}{suffix}"
    
    try:
        content = await file.read()
        save_path.write_bytes(content)
        
        # 解析并入库
        result = await ingestion_service.ingest(
            file_path=str(save_path),
            user_id=current_user,
            category=category,
            extra_metadata={"original_filename": file.filename},
            title=Path(file.filename).stem,
        )

        # 新文档入库后列表必变，先失效缓存再返回
        await _invalidate_list_cache(current_user, category)

        logger.info(
            "document_uploaded",
            document_id=result.document_id,
            chunks=result.chunk_count,
            filename=file.filename,
        )

        return UploadResponse(
            document_id=result.document_id,
            title=result.title,
            chunks=result.chunk_count,
        )
        
    except Exception as e:
        logger.error("upload_failed", error=str(e))
        if save_path.exists():
            save_path.unlink()
        raise HTTPException(status_code=500, detail=f"上传失败: {str(e)}")


@router.get("/list", response_model=DocumentListResponse)
async def list_documents(
    category: str | None = None,
    current_user: str = Depends(get_current_user),
):
    """
    获取当前登录用户的文档列表（含切片数），按上传时间倒序。

    cache-aside：先读 Redis，未命中再查库并回填。缓存读写失败都降级到直查库，
    缓存只是加速手段，不能因为 Redis 抖动让列表接口 5xx。

    Args:
        category: 按类别过滤（课件/试卷/作业），不传则返回全部
    """
    cache_key = DOCS_LIST_KEY.format(user_id=current_user, category=category or "all")
    redis = None
    try:
        redis = await get_redis()
        cached = await redis.get(cache_key)
    except Exception as exc:
        logger.warning(
            "doc_list_cache_read_failed", error=str(exc), user_id=current_user
        )
        cached = None

    if cached:
        try:
            data = json.loads(cached)
            return DocumentListResponse(
                documents=[DocumentItem(**item) for item in data["documents"]],
                total=data["total"],
            )
        except (TypeError, ValueError, KeyError) as exc:
            # 缓存内容损坏（例如旧版本结构）时当作未命中，别让脏数据打挂接口
            logger.warning(
                "doc_list_cache_corrupted", error=str(exc), user_id=current_user, key=cache_key
            )

    try:
        documents = await ingestion_service.list_documents(
            user_id=current_user, category=category
        )
    except Exception as e:
        logger.error("list_documents_failed", error=str(e), user_id=current_user)
        raise HTTPException(status_code=500, detail=f"获取文档列表失败: {str(e)}")

    result = DocumentListResponse(
        documents=[DocumentItem(**doc) for doc in documents],
        total=len(documents),
    )

    if redis is not None:
        try:
            await redis.setex(cache_key, DOCS_LIST_TTL, result.model_dump_json())
        except Exception as exc:
            logger.warning(
                "doc_list_cache_write_failed", error=str(exc), user_id=current_user
            )

    return result


@router.get("/search")
async def search_documents(
    query: str,
    limit: int = 5,
    current_user: str = Depends(get_current_user),
):
    """
    在当前登录用户的文档内做向量语义检索。

    Args:
        query: 查询文本
        limit: 返回结果数
    """
    try:
        results = await ingestion_service.search(query, current_user, limit)
        return {"results": results}
    except Exception as e:
        logger.error("search_failed", error=str(e), user_id=current_user)
        raise HTTPException(status_code=500, detail=f"检索失败: {str(e)}")
