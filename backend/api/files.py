"""笔记本内文件路由：上传（内容寻址去重）与移除（引用计数）。

路径按 ADR-001 的契约设计成 /notebooks/{notebook_id}/files，
所以这里的 router 复用 /notebooks 前缀；笔记本自身的 CRUD 在 api/notebooks.py。

上传接口刻意不接收 category：新模型里文件归属由笔记本决定，分类概念已删除。
"""

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from auth.dependencies import get_current_user
from services.file_service import file_service

router = APIRouter(prefix="/notebooks", tags=["files"])


class FileEnabledUpdate(BaseModel):
    """停用只影响本笔记本的检索，不删文件、不影响其它笔记本。"""

    enabled: bool


class UploadFileResponse(BaseModel):
    file_id: str
    title: str
    chunk_count: int
    deduped: bool
    category: str


@router.post("/{notebook_id}/files", response_model=UploadFileResponse)
async def upload_file_to_notebook(
    notebook_id: str,
    file: UploadFile = File(...),
    category: str = Form("material"),
    current_user: str = Depends(get_current_user),
):
    """上传文件到笔记本。

    同一用户同一内容第二次上传会命中内容寻址：不落盘、不解析、不 embedding，
    只补一条 notebook_files 关系并返回 deduped=true。
    """
    result = await file_service.upload(
        notebook_id=notebook_id,
        user_id=current_user,
        filename=file.filename or "",
        content=await file.read(),
        category=category,
    )
    return UploadFileResponse(**result)


@router.get("/{notebook_id}/files/{file_id}/raw")
async def get_file_raw(
    notebook_id: str,
    file_id: str,
    current_user: str = Depends(get_current_user),
):
    """按 id 取回原文件（前端原文定位：sources 里的 file_id + page_number）。

    登录与笔记本归属都在服务层校验；文件不在这个笔记本里按 404 处理，也不区分
    「别人的笔记本」——否则 file_id 又会变成一条跨笔记本探测信道。inline 是为了
    让浏览器直接预览 PDF，而不是每次弹「另存为」。
    """
    raw = await file_service.open_for_download(
        notebook_id=notebook_id, user_id=current_user, file_id=file_id
    )
    return FileResponse(
        raw["path"],
        media_type=raw["media_type"],
        filename=raw["filename"],
        content_disposition_type="inline",
    )


@router.patch("/{notebook_id}/files/{file_id}", status_code=204)
async def set_file_enabled(
    notebook_id: str,
    file_id: str,
    payload: FileEnabledUpdate,
    current_user: str = Depends(get_current_user),
):
    """启用/停用文件。停用后本笔记本检索不再命中它，但文件仍在列表里。"""
    await file_service.set_enabled(
        notebook_id=notebook_id,
        user_id=current_user,
        file_id=file_id,
        enabled=payload.enabled,
    )


@router.delete("/{notebook_id}/files/{file_id}", status_code=204)
async def remove_file_from_notebook(
    notebook_id: str,
    file_id: str,
    current_user: str = Depends(get_current_user),
):
    """从笔记本移除文件；该文件在所有笔记本引用归零时才删 files 行与 chunks。"""
    await file_service.remove(
        notebook_id=notebook_id, user_id=current_user, file_id=file_id
    )
