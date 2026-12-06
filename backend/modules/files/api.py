"""笔记本内文件路由：上传（内容寻址去重）与移除（引用计数）。

路径按 ADR-001 的契约设计成 /notebooks/{notebook_id}/files，
所以这里的 router 复用 /notebooks 前缀；笔记本自身的 CRUD 在 api/notebooks.py。

上传接口刻意不接收 category：新模型里文件归属由笔记本决定，分类概念已删除。
"""

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from modules.auth.gate import get_current_user
from modules.files.service import file_service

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


class PageImagePage(BaseModel):
    """某一页有几张图（页号 1 起，与 chunks.page_number 同一口径）。"""

    page_number: int
    count: int


class PageImagesResponse(BaseModel):
    """原文预览页头那一行：`第 12 页 · 2 张图`。

    `scanned=False` 表示这份文件没抽过图（S2 之前入库的老文件）：前端什么都不显示，
    不许把「没抽过」演成「0 张图」。
    """

    scanned: bool
    pages: list[PageImagePage]


class ReferenceQuestion(BaseModel):
    """这个知识点以前考过的一道真题（S5，只读参考）。

    刻意**不带** `stem` / `answer`：40 个点 × 3 道 = 120 条，两者都是 text（答案还会
    是跨页拼接的整段），列表带上就是几十 KB。列表只要「第几题、第几问、哪一页、哪份
    卷」——界面上那句「真题 2024 第 3 题(2)」正好只要这些。
    """

    number: int
    sub_number: int
    page_from: int | None = None
    file_name: str | None = None


class KnowledgePointItem(BaseModel):
    """清单里的一条。`page` 只在 PDF 有意义（DOCX 恒 null）。

    `shared=True` 表示这个概念在本笔记本的**别的文件**里也有证据（P1 §4）：答这道题
    可能需要另一份资料。它不改变「这一行属于谁」——本文件这一行的章节与页码永远是
    本文件那一块的。老行（`point_id IS NULL`）照旧读自己的冗余列，`shared` 恒 false：
    那时候没有跨文件的证据表，也不知道别的文件是否讲过同一个概念。

    `point_id` 是**笔记本级**知识点那一行的 id（`notebook_knowledge_points.id`）。
    参考题就是按它查的，所以它必须在响应里：套卡里的知识点行是另一个 id，拿错了恒
    0 行且不报错。老行是 null。
    """

    point: str
    chapter: str
    page: int | None
    shared: bool = False
    point_id: str | None = None
    # 参考题：试卷切成题并标过知识点之后才有值。不参与出题
    reference_questions: list[ReferenceQuestion] = []


class FileKnowledgePointsResponse(BaseModel):
    """一份资料的知识点清单（详情页折叠区「这份资料的知识点（N）」）。

    `status` 是提炼状态，五个终态加一个 `missing`（还没提炼过）：

    - `ok`：清单可用
    - `empty`：有文字层但一个点都没提炼出来
    - `no_text_layer`：扫描件，没有可提取的文字
    - `failed`：提炼失败，下次出题会再试
    - `gave_up`：连续失败到上限，不再自动重试
    - `missing`：还没提炼过（详情页不显示折叠区）

    `batch_total` / `batch_done` 给出「正在整理这份资料的知识点（1/3）」那个进度；
    `done < total` 时前端显示进行中，而不是把 `failed` 直接演成「失败」。
    """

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
