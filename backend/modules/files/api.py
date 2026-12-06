
from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from modules.auth.gate import get_current_user
from modules.files.service import file_service

router = APIRouter(prefix="/notebooks", tags=["files"])


class FileEnabledUpdate(BaseModel):

    enabled: bool


class UploadFileResponse(BaseModel):
    file_id: str
    title: str
    chunk_count: int
    deduped: bool
    category: str


class PageImagePage(BaseModel):

    page_number: int
    count: int


class PageImagesResponse(BaseModel):

    scanned: bool
    pages: list[PageImagePage]


class ReferenceQuestion(BaseModel):

    number: int
    sub_number: int
    page_from: int | None = None
    file_name: str | None = None


class KnowledgePointItem(BaseModel):

    point: str
    chapter: str
    page: int | None
    shared: bool = False
    point_id: str | None = None
    reference_questions: list[ReferenceQuestion] = []


class FileKnowledgePointsResponse(BaseModel):

    status: str
    truncated: bool
    points: list[KnowledgePointItem]
    batch_total: int
    batch_done: int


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


@router.get(
    "/{notebook_id}/files/{file_id}/page-images",
    response_model=PageImagesResponse,
)
async def get_file_page_images(
    notebook_id: str,
    file_id: str,
    current_user: str = Depends(get_current_user),
):
    """这份 PDF 哪些页有图、各几张（只读，不返回图片字节）。

    S2 只把「这一页有图」变成可查询的事实：原文预览页头拿它写一行
    「第 12 页 · 2 张图」。归属校验在服务层，非本笔记本的文件一律 404。
    """
    return await file_service.page_image_counts(
        notebook_id=notebook_id, user_id=current_user, file_id=file_id
    )


@router.get(
    "/{notebook_id}/files/{file_id}/knowledge-points",
    response_model=FileKnowledgePointsResponse,
)
async def get_file_knowledge_points(
    notebook_id: str,
    file_id: str,
    current_user: str = Depends(get_current_user),
):
    """这份资料的知识点清单（只读；不会触发现场提炼）。

    Q2 之后知识点是**按文件**提炼并缓存的，所以它既是「这份资料讲了什么」的展示，
    也是「下一套题要不要再花几十秒提炼」的依据。归属校验与 `GET …/raw` 同一条：
    非本人 / 不在本笔记本里一律 404。

    每条点还带 `reference_questions`（这个点以前考过的真题，S5）。**打开这个接口是
    分类的唯一触发点**：后台会排一次该笔记本的试卷分类，双指纹保证已标过的不再调
    模型。本次响应仍返回「已有的映射」，不等待分类结果。
    """
    return await file_service.knowledge_points(
        notebook_id=notebook_id, user_id=current_user, file_id=file_id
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
