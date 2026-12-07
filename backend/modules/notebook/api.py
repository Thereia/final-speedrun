
from fastapi import APIRouter, Depends
from pydantic import BaseModel, model_validator

from modules.auth.gate import get_current_user
from modules.preference.scheduler import preference_scheduler as scheduler
from modules.notebook.service import notebook_service

router = APIRouter(prefix="/notebooks", tags=["notebooks"])


class NotebookCreateRequest(BaseModel):
    title: str


class NotebookUpdateRequest(BaseModel):

    title: str | None = None
    is_pinned: bool | None = None
    is_archived: bool | None = None

    @model_validator(mode="after")
    def _require_at_least_one_field(self):
        if self.title is None and self.is_pinned is None and self.is_archived is None:
            raise ValueError("至少提供 title、is_pinned 或 is_archived 之一")
        return self


class NotebookFileItem(BaseModel):
    file_id: str
    title: str
    doc_type: str
    category: str = "material"
    chunk_count: int
    added_at: str | None = None
    is_enabled: bool = True
    exam_layout: str | None = None
    exam_question_count: int = 0
    exam_page_count: int = 0
    exam_classified_count: int = 0
    exam_unclassified_count: int = 0


class NotebookSummary(BaseModel):
    notebook_id: str
    title: str
    created_at: str | None = None
    updated_at: str | None = None
    last_message_at: str | None = None
    file_count: int = 0
    message_count: int = 0
    is_pinned: bool = False
    is_archived: bool = False


class NotebookDetail(BaseModel):
    notebook_id: str
    title: str
    created_at: str | None = None
    updated_at: str | None = None
    last_message_at: str | None = None
    file_count: int = 0
    message_count: int = 0
    is_pinned: bool = False
    is_archived: bool = False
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
    """当前用户的笔记本列表。

    排序口径固定：is_pinned DESC, COALESCE(last_message_at, updated_at) DESC。
    已归档的照样返回（is_archived=True），排序不因归档而变。
    """
    notebooks = await notebook_service.list_for_user(current_user)
    return NotebookListResponse(
        notebooks=[NotebookSummary(**item) for item in notebooks]
    )


@router.get("/{notebook_id}", response_model=NotebookDetail)
async def get_notebook(
    notebook_id: str,
    current_user: str = Depends(get_current_user),
):
    """笔记本详情（含文件列表；标题取各自上传时的名字）。

    详情返回之后顺手叫一声「打开笔记本」的偏好复盘：调度器只排后台任务，
    响应不等它；到期与否、失败与否都不影响这个 200。
    """
    data = await notebook_service.get(notebook_id=notebook_id, user_id=current_user)
    scheduler.maybe_review_on_open(current_user, notebook_id)
    return NotebookDetail(
        notebook_id=data["notebook_id"],
        title=data["title"],
        created_at=data["created_at"],
        updated_at=data["updated_at"],
        last_message_at=data["last_message_at"],
        file_count=data["file_count"],
        message_count=data["message_count"],
        is_pinned=data["is_pinned"],
        is_archived=data["is_archived"],
        files=[NotebookFileItem(**item) for item in data["files"]],
    )


@router.patch("/{notebook_id}", response_model=NotebookSummary)
async def update_notebook(
    notebook_id: str,
    req: NotebookUpdateRequest,
    current_user: str = Depends(get_current_user),
):
    """重命名 / 置顶 / 归档；三个字段至少给一个。

    别的用户的笔记本 id 一律 404（不存在与不是我的同形），不给跨账号探测留信道。
    标题为空或超过 200 字按 422 拒绝（不静默截断）。归档只改 archived_at，
    不删消息、也不把笔记本从列表里摘掉。
    """
    data = await notebook_service.update(
        notebook_id=notebook_id,
        user_id=current_user,
        title=req.title,
        is_pinned=req.is_pinned,
        is_archived=req.is_archived,
    )
    return NotebookSummary(**data)


@router.delete("/{notebook_id}", status_code=204)
async def delete_notebook(
    notebook_id: str,
    current_user: str = Depends(get_current_user),
):
    """删除笔记本；消息与生成记录由外键级联删除，文件在引用归零时一并回收。"""
    await notebook_service.delete(notebook_id=notebook_id, user_id=current_user)
