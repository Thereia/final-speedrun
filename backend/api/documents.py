"""文档路由：只做 HTTP 适配。

上传/列表/检索/删除的编排都在 services/document_service.py，
这里只负责取参数、注入 JWT 身份、把结果编码成响应模型。
"""

from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel
import structlog

from auth.dependencies import get_current_user
from services.document_service import SUPPORTED_SUFFIXES, document_service

logger = structlog.get_logger()
router = APIRouter(prefix="/documents", tags=["documents"])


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


class DeleteResponse(BaseModel):
    document_id: str
    deleted: bool = True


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
    suffix = Path(file.filename).suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise HTTPException(status_code=400, detail="只支持 PDF 和 DOCX 格式")

    try:
        result = await document_service.upload_document(
            content=await file.read(),
            filename=file.filename,
            user_id=current_user,
            category=category,
        )
    except Exception as e:
        logger.error("upload_failed", error=str(e))
        raise HTTPException(status_code=500, detail=f"上传失败: {e}") from e

    return UploadResponse(
        document_id=result.document_id,
        title=result.title,
        chunks=result.chunk_count,
    )


@router.get("/list", response_model=DocumentListResponse)
async def list_documents(
    category: str | None = None,
    current_user: str = Depends(get_current_user),
):
    """
    获取当前登录用户的文档列表（含切片数），按上传时间倒序。

    Args:
        category: 按类别过滤（课件/试卷/作业），不传则返回全部
    """
    try:
        data = await document_service.list_documents(
            user_id=current_user, category=category
        )
    except Exception as e:
        logger.error("list_documents_failed", error=str(e), user_id=current_user)
        raise HTTPException(status_code=500, detail=f"获取文档列表失败: {e}") from e

    return DocumentListResponse(
        documents=[DocumentItem(**doc) for doc in data["documents"]],
        total=data["total"],
    )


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
        results = await document_service.search(query, current_user, limit)
        return {"results": results}
    except Exception as e:
        logger.error("search_failed", error=str(e), user_id=current_user)
        raise HTTPException(status_code=500, detail=f"检索失败: {e}") from e


@router.delete("/{document_id}", response_model=DeleteResponse)
async def delete_document(
    document_id: str,
    current_user: str = Depends(get_current_user),
):
    """
    删除当前用户的一篇文档：切片、文档行、落盘文件一并清理，并失效列表缓存。

    删别人的文档返回 403，删不存在（或已被并发删掉）的返回 404，
    两者都由 services 层抛 AppException 家族，全局异常处理器渲染统一 envelope。
    """
    deleted_id = await document_service.delete_document(
        document_id=document_id, user_id=current_user
    )
    return DeleteResponse(document_id=deleted_id, deleted=True)
