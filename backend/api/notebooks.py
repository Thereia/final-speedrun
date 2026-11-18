"""笔记本路由：只做 HTTP 适配。

归属校验、文件计数、删除时的引用计数清理都在 services/notebook_service.py；
与文件相关的两个端点（上传 / 移除）在 api/files.py。
"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from auth.dependencies import get_current_user
from services.notebook_service import notebook_service

router = APIRouter(prefix="/notebooks", tags=["notebooks"])


class NotebookCreateRequest(BaseModel):
    title: str


class NotebookUpdateRequest(BaseModel):
    title: str


class NotebookFileItem(BaseModel):
    file_id: str
    title: str
    doc_type: str
    chunk_count: int
    added_at: str | None = None
    # 是否参与本笔记本的检索。停用不等于删除（见 services/file_service.set_enabled）
    is_enabled: bool = True


class NotebookSummary(BaseModel):
    notebook_id: str
    title: str
    created_at: str | None = None
    updated_at: str | None = None
    file_count: int = 0


class NotebookDetail(BaseModel):
    notebook_id: str
    title: str
    created_at: str | None = None
    updated_at: str | None = None
    files: list[NotebookFileItem]


class NotebookListResponse(BaseModel):
    notebooks: list[NotebookSummary]


@router.post("", response_model=NotebookSummary)
async def create_notebook(
    req: NotebookCreateRequest,
    current_user: str = Depends(get_current_user),
):
    """新建笔记本；同一用户可建多个，互不干扰。"""
    data = await notebook_service.create(user_id=current_user, title=req.title)
    return NotebookSummary(**data)


@router.get("", response_model=NotebookListResponse)
async def list_notebooks(current_user: str = Depends(get_current_user)):
    """当前用户的笔记本列表（按最近更新倒序，含文件数）。"""
    notebooks = await notebook_service.list_for_user(current_user)
    return NotebookListResponse(
        notebooks=[NotebookSummary(**item) for item in notebooks]
    )


@router.get("/{notebook_id}", response_model=NotebookDetail)
async def get_notebook(
    notebook_id: str,
    current_user: str = Depends(get_current_user),
):
    """笔记本详情（含文件列表；标题取各自上传时的名字）。"""
    data = await notebook_service.get(notebook_id=notebook_id, user_id=current_user)
    return NotebookDetail(
        notebook_id=data["notebook_id"],
        title=data["title"],
        created_at=data["created_at"],
        updated_at=data["updated_at"],
        files=[NotebookFileItem(**item) for item in data["files"]],
    )


@router.patch("/{notebook_id}", response_model=NotebookSummary)
async def rename_notebook(
    notebook_id: str,
    req: NotebookUpdateRequest,
    current_user: str = Depends(get_current_user),
):
    """重命名笔记本。"""
    data = await notebook_service.rename(
        notebook_id=notebook_id, user_id=current_user, title=req.title
    )
    return NotebookSummary(**data)


@router.delete("/{notebook_id}", status_code=204)
async def delete_notebook(
    notebook_id: str,
    current_user: str = Depends(get_current_user),
):
    """删除笔记本；仅在文件引用归零时连带删掉文件与切片。"""
    await notebook_service.delete(notebook_id=notebook_id, user_id=current_user)
