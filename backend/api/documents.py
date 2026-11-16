from fastapi import APIRouter, UploadFile, File, HTTPException
from pydantic import BaseModel
from parsers.ingestion import DocumentIngestionService
from pathlib import Path
import uuid
import structlog

logger = structlog.get_logger()
router = APIRouter(prefix="/documents", tags=["documents"])
ingestion_service = DocumentIngestionService()

# 上传目录
UPLOAD_DIR = Path("./uploads")
UPLOAD_DIR.mkdir(exist_ok=True)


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
    user_id: str = "default_user",
    category: str = "课件",
):
    """
    上传课程文档（PDF/DOCX），自动解析并入库。
    
    Args:
        file: 文档文件
        user_id: 用户 ID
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
        document_id = await ingestion_service.ingest(
            file_path=str(save_path),
            user_id=user_id,
            category=category,
            extra_metadata={"original_filename": file.filename},
        )
        
        # 获取切片数（从日志或重新解析，这里简化）
        logger.info("document_uploaded", document_id=document_id, filename=file.filename)
        
        return UploadResponse(
            document_id=document_id,
            title=Path(file.filename).stem,
            chunks=0,  # 实际应从数据库查询
        )
        
    except Exception as e:
        logger.error("upload_failed", error=str(e))
        if save_path.exists():
            save_path.unlink()
        raise HTTPException(status_code=500, detail=f"上传失败: {str(e)}")


@router.get("/list", response_model=DocumentListResponse)
async def list_documents(
    user_id: str = "default_user",
    category: str | None = None,
):
    """
    获取用户的文档列表（含切片数），按上传时间倒序。

    Args:
        user_id: 用户 ID
        category: 按类别过滤（课件/试卷/作业），不传则返回全部
    """
    try:
        documents = await ingestion_service.list_documents(user_id=user_id, category=category)
        return DocumentListResponse(
            documents=[DocumentItem(**doc) for doc in documents],
            total=len(documents),
        )
    except Exception as e:
        logger.error("list_documents_failed", error=str(e), user_id=user_id)
        raise HTTPException(status_code=500, detail=f"获取文档列表失败: {str(e)}")


@router.get("/search")
async def search_documents(
    query: str,
    user_id: str = "default_user",
    limit: int = 5,
):
    """
    向量语义检索文档。
    
    Args:
        query: 查询文本
        user_id: 用户 ID
        limit: 返回结果数
    """
    try:
        results = await ingestion_service.search(query, user_id, limit)
        return {"results": results}
    except Exception as e:
        logger.error("search_failed", error=str(e))
        raise HTTPException(status_code=500, detail=f"检索失败: {str(e)}")
