"""文件用例编排：内容寻址去重、入库、引用计数删除。

设计要点（ADR-001）：
- 去重键是 (user_id, sha256)：同一用户重复上传同一份内容时，不落盘、
  不解析、不 embedding，只补一条 notebook_files 关系，返回 deduped=true。
- 删除是引用计数：从笔记本删文件只删关系；该 file 在所有笔记本的引用
  归零时才删 files 行、chunks 与落盘文件。
- 一个 file 可以被多个笔记本引用，各自在 notebook_files.display_name 里
  保存「上传时的名字」，因此同一个文件在两个笔记本里可以显示不同标题。
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime
from pathlib import Path

import structlog
from sqlalchemy.exc import IntegrityError

from exceptions import NotFoundException, ValidationError
from parsers.ingestion import FileIngestionService
from modules.exam.classify import schedule_classify
from modules.exam.split import schedule_split as schedule_exam_split
from modules.files.points import FilePointsService
from modules.files.store import FILE_STORE_DIR, PAGE_IMAGE_SUBDIR, delete_orphaned_file, remove_file_artifacts
from modules.notebook.service import NotebookService, notebook_service
from storage.database import get_session
from modules.files.repository import FileRepository
from modules.notebook.service import NotebookService

logger = structlog.get_logger()

# 文件名上限：数据库列是 VARCHAR(500)，留余量取 200
MAX_FILENAME_CHARS = 200

# 上传白名单。Markdown 有格式自带的标题层级，TXT 没有结构但也要能进来——
# 「没有结构」是终态分支，不是拒收理由。
SUPPORTED_SUFFIXES = {".pdf", ".docx", ".md", ".markdown", ".txt"}

# 下载接口按 doc_type 给 media_type：PDF 要 application/pdf 浏览器才会内联预览
MEDIA_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    # 纯文本要带 charset，否则浏览器按系统默认编码解码，中文变乱码
    "md": "text/markdown; charset=utf-8",
    "markdown": "text/markdown; charset=utf-8",
    "txt": "text/plain; charset=utf-8",
}


class FileService:
    """笔记本内文件的用例编排。"""

    def __init__(
        self,
        notebook_service: NotebookService | None = None,
        ingestion_service: FileIngestionService | None = None,
        session_factory=get_session,
        file_store_dir: Path | str | None = None,
    ) -> None:
        self.notebook_service = notebook_service or NotebookService()
        self.ingestion_service = ingestion_service or FileIngestionService()
        self._session = session_factory
        # SQL 在 storage/file_repository.py（files / notebook_files / chunks / 页图）与
        # storage/notebook_repository.py（notebooks 的 updated_at）；这里只做校验、
        # 事务编排、日志、错误映射与磁盘操作。
        self.repository = FileRepository()
        # 文件级知识点的只读视图。用**注入的** session 工厂建，与
        # `QuizGenerationService` 同一处理：换工厂时缓存层要跟着换
        self._file_points = FilePointsService(session_factory=session_factory)
        self.file_store_dir = (
            Path(file_store_dir) if file_store_dir is not None else FILE_STORE_DIR
        )
        self.file_store_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # 上传
    # ------------------------------------------------------------------

    async def set_exam_layout(self, session, file_id, layout) -> None:
        """记录这份卷的版式判定（`files.exam_layout`）。写入口在本模块。"""
        await self.repository.set_exam_layout(session, file_id, layout)

    async def quiz_source_file_ids(self, session, **kwargs):
        """出题侧要的「这些文件里可出题的那几份」。表的读写只在 files 模块内。"""
        return await self.repository.quiz_source_file_ids(session, **kwargs)

    async def sampled_chunks(self, session, **kwargs):
        """按节分层抽样片段（出题用它取候选块）。"""
        return await self.repository.sampled_chunks(session, **kwargs)

    async def upload(
        self,
        *,
        notebook_id: str,
        user_id: str,
        filename: str,
        content: bytes,
        category: str = "material",
    ) -> dict:
        """上传文件到笔记本；同用户同内容第二次上传走去重分支。

        category: material = 课件（切块 + 向量化）；exam = 试卷/作业（原文，不向量化）。

        Returns:
            {"file_id", "title", "chunk_count", "deduped", "category"}
        """
        # 归属先判：删/传别人的笔记本一律 404（与其它入口同一口径），不要等到落盘之后
        await self.notebook_service.require_notebook(notebook_id, user_id)

        if category not in ("material", "exam"):
            raise ValidationError("文件类型只能是 material（课件）或 exam（试卷/作业）")

        safe_name = Path(filename or "").name.strip()
        suffix = Path(safe_name).suffix.lower()
        if suffix not in SUPPORTED_SUFFIXES:
            raise ValidationError("只支持 PDF、DOCX、Markdown（.md/.markdown）与 TXT 格式")
        if not content:
            raise ValidationError("文件内容为空")
        # 数据库 original_filename 是 VARCHAR(500)，超长会让写库直接 500。
        # 在入口挡掉，给出可读原因。
        if len(safe_name) > MAX_FILENAME_CHARS:
            raise ValidationError(
                f"文件名过长（最多 {MAX_FILENAME_CHARS} 个字符），请改短后重试"
            )

        sha256 = hashlib.sha256(content).hexdigest()
        existing = await self._find_file(user_id, sha256, category)

        if existing is not None:
            # 命中内容寻址：不落盘、不解析、不 embedding
            file_id = existing["file_id"]
            chunk_count = existing["chunk_count"]
            deduped = True
            logger.info(
                "file_deduped",
                user_id=user_id,
                file_id=str(file_id),
                sha256=sha256[:12],
                notebook_id=notebook_id,
            )
        else:
            file_id = uuid.uuid4()
            save_path = self.file_store_dir / f"{file_id}{suffix}"
            save_path.write_bytes(content)
            try:
                result = await self.ingestion_service.ingest(
                    file_id=file_id,
                    file_path=str(save_path),
                    user_id=user_id,
                    original_filename=safe_name,
                    sha256=sha256,
                    size=len(content),
                    category=category,
                    # 图跟着本服务的落盘根走：测试注入 tmp_path 时不会写进仓库
                    file_store_dir=self.file_store_dir,
                )
            except IntegrityError:
                # 并发上传同一份内容：另一个请求先写了 files 行（唯一约束挡住）
                self._remove_stored_file(save_path)
                existing = await self._find_file(user_id, sha256, category)
                if existing is None:
                    raise
                file_id = existing["file_id"]
                chunk_count = existing["chunk_count"]
                deduped = True
            except BaseException:
                # 解析 / embedding / 写库失败，别留孤儿文件
                self._remove_stored_file(save_path)
                raise
            else:
                chunk_count = result.chunk_count
                deduped = False

        await self._attach_file(notebook_id, file_id, safe_name)
        await self._touch_notebook(notebook_id)

        if category == "exam" and not deduped:
            # 上传成功后后台切题（P2 §4.1）：不阻塞上传响应，失败也只落日志。
            #
            # 两个「不排期」的情形都是刻意的：
            # - 视觉没配（`schedule_split` 自己返回 None）：最常见的部署形态，排一个必然
            #   什么都不写的任务只是噪音
            # - 命中内容寻址（`deduped`）：同一份卷第二次上传不落盘、不解析，也就不会
            #   重切；「存量卷还没切」由出题那条兜底路径负责（每次最多 2 份）
            schedule_exam_split(str(file_id), session_factory=self._session)

        return {
            "file_id": str(file_id),
            "title": safe_name,
            "chunk_count": chunk_count,
            "deduped": deduped,
            "category": category,
        }

    # ------------------------------------------------------------------
    # 删除（引用计数）
    # ------------------------------------------------------------------

    async def set_enabled(
        self, *, notebook_id: str, user_id: str, file_id: str, enabled: bool
    ) -> None:
        """启用/停用某文件在本笔记本的检索参与度。

        停用不等于删除：文件仍在列表里、chunks 与其它笔记本的引用都不受影响，
        只是本笔记本的检索不再命中它。删除会连带影响引用同一份内容的其它笔记本，
        所以「先放着不用」必须靠这个开关而不是靠删。
        """
        await self.notebook_service.require_notebook(notebook_id, user_id)

        nid = _uuid_or_none(notebook_id)
        if nid is None:
            raise NotFoundException("笔记本不存在")
        fid = _uuid_or_none(file_id)
        if fid is None:
            raise NotFoundException("文件不在该笔记本中")

        async with self._session() as session:
            updated = await self.repository.set_enabled(
                session, notebook_id=nid, file_id=fid, enabled=enabled
            )
            if updated == 0:
                raise NotFoundException("文件不在该笔记本中")

    async def remove(self, *, notebook_id: str, user_id: str, file_id: str) -> None:
        """从笔记本移除文件；该文件在所有笔记本引用归零时才真删。"""
        await self.notebook_service.require_notebook(notebook_id, user_id)

        nid = _uuid_or_none(notebook_id)
        if nid is None:
            raise NotFoundException("笔记本不存在")
        fid = _uuid_or_none(file_id)
        if fid is None:
            raise NotFoundException("文件不在该笔记本中")

        orphan_path: str | None = None
        relation_deleted = False
        async with self._session() as session:
            removed = await self.repository.detach(
                session, notebook_id=nid, file_id=fid
            )
            relation_deleted = removed > 0

            if relation_deleted:
                # 引用归零才删 chunks 与 files 行；落盘路径等事务提交后再删
                _, orphan_path = await delete_orphaned_file(
                    session, file_id=fid, user_id=user_id
                )

                # 与删除同一个事务：列表排序键看的是 updated_at
                await self.notebook_service.touch(session, nid, datetime.utcnow())

        # 业务异常放在事务结束之后抛：get_session 会把 session 内的任何异常
        # 记成 database_session_error，404 不该被当成数据库故障刷日志。
        if not relation_deleted:
            raise NotFoundException("文件不在该笔记本中")

        if orphan_path is not None:
            self._remove_stored_file(orphan_path)

        logger.info(
            "file_removed_from_notebook",
            notebook_id=str(nid),
            file_id=str(fid),
            user_id=user_id,
            file_deleted=orphan_path is not None,
        )

    # ------------------------------------------------------------------
    # 页图（S2）：这一页有几张
    # ------------------------------------------------------------------

    async def page_image_counts(
        self, *, notebook_id: str, user_id: str, file_id: str
    ) -> dict:
        """本笔记本内某份 PDF「哪些页有图、各几张」。

        Returns:
            {"scanned": bool, "pages": [{"page_number": int, "count": int}, ...]}

        `scanned=False` 表示这份文件**没抽过图**（`image_extraction_version IS NULL`
        的老文件）。此时 `pages` 是空列表，前端什么都不显示——「没抽过」和「抽过、
        这页没图」是两件事，拿 0 张冒充后者是在撒谎。

        归属校验与 `open_for_download` 同一条：笔记本不存在、不是自己的、文件不在
        这个笔记本里，一律 404「文件不存在」，不给跨笔记本探测留信道。
        """
        await self.notebook_service.require_notebook(notebook_id, user_id)

        nid = _uuid_or_none(notebook_id)
        fid = _uuid_or_none(file_id)
        if nid is None or fid is None:
            raise NotFoundException("文件不存在")

        async with self._session() as session:
            row = await self.repository.page_scan_state(
                session, notebook_id=nid, file_id=fid
            )

            if row is None:
                raise NotFoundException("文件不存在")
            if row["image_extraction_version"] is None:
                # 文件在，只是没抽过图（S2 之前入库的老文件）
                return {"scanned": False, "pages": []}

            rows = await self.repository.image_counts_by_page(session, fid)

        return {
            "scanned": True,
            "pages": [
                {"page_number": page["page_number"], "count": page["image_count"]}
                for page in rows
            ],
        }

    # ------------------------------------------------------------------
    # 文件级知识点（Q2 的只读视图）
    # ------------------------------------------------------------------

    async def knowledge_points(
        self, *, notebook_id: str, user_id: str, file_id: str
    ) -> dict:
        """本笔记本内某份资料的知识点清单与提炼状态（**只读，绝不触发提炼**）。

        Returns:
            `{"status", "truncated", "points", "batch_total", "batch_done"}`，
            与 `file_points_service.read_points` 同形状。`status="missing"` 表示这份
            资料还没提炼过（详情页据此不显示折叠区）。

        「只读」是刻意的：详情页打开一次就现场提炼是错的——那是出题时的事，而且一份
        教材的清单要几十秒。用户点开资料想看的是已有的结果，没有就说没有。

        **副作用只有一个，而且是后台的**：顺手排一次试卷分类（S5）。分类的结果就是
        「这个点以前考过什么」（参考题），而这里正是唯一要看它的地方。排期不阻塞这个
        GET，也不看结果；双指纹保证已标过的不再调模型。

        归属校验与 `open_for_download` / `page_image_counts` 同一条：笔记本不存在、
        不是自己的、文件不在这个笔记本里，一律 404「文件不存在」，不给跨笔记本探测
        留信道。
        """
        await self.notebook_service.require_notebook(notebook_id, user_id)

        nid = _uuid_or_none(notebook_id)
        fid = _uuid_or_none(file_id)
        if nid is None or fid is None:
            raise NotFoundException("文件不存在")

        async with self._session() as session:
            found = await self.repository.belongs_to_notebook(
                session, notebook_id=nid, file_id=fid
            )
        if not found:
            raise NotFoundException("文件不存在")

        # 后台排一次分类（不 await）：参考题是这里才需要的，所以触发点也只能在这里
        schedule_classify(str(nid), session_factory=self._session)

        return await self._file_points.read_points(str(fid), str(nid))

    # ------------------------------------------------------------------
    # 取原文件
    # ------------------------------------------------------------------
    async def open_for_download(
        self, *, notebook_id: str, user_id: str, file_id: str
    ) -> dict:
        """按 id 取回本笔记本内某个文件的原件（原文定位的地基）。

        Returns:
            {"path": Path, "media_type": str, "filename": str}

        三道校验缺一不可，失败一律 404「文件不存在」：

        1. 笔记本归属复用 require_notebook：不存在与他人所有都是 404（与其它
           入口同一口径，不留 403/404 的分叉）；
        2. 文件必须在这个笔记本里。如果 file 存在但不在该笔记本同样返回 404，
           接口就成了跨笔记本的存在性探测信道；
        3. file_path 来自数据库，解析后必须仍在 file_store_dir 内。脏数据不能
           把这个接口变成任意文件读取器。

        停用的文件照常返回：停用只影响检索，数据没删。
        """
        await self.notebook_service.require_notebook(notebook_id, user_id)

        nid = _uuid_or_none(notebook_id)
        fid = _uuid_or_none(file_id)
        if nid is None or fid is None:
            raise NotFoundException("文件不存在")

        async with self._session() as session:
            row = await self.repository.notebook_file(
                session, notebook_id=nid, file_id=fid
            )

        if row is None or not row["file_path"]:
            raise NotFoundException("文件不存在")

        root = self.file_store_dir.resolve()
        resolved = Path(row["file_path"]).resolve()
        if not resolved.is_relative_to(root):
            logger.warning(
                "file_download_outside_store",
                file_id=str(fid),
                file_path=str(row["file_path"]),
                file_store=str(root),
            )
            raise NotFoundException("文件不存在")
        if not resolved.is_file():
            # 行还在、盘上没了：对调用方就是「取不到」，不是 500
            raise NotFoundException("文件不存在")

        doc_type = (row["doc_type"] or resolved.suffix.lstrip(".")).lower()
        return {
            "path": resolved,
            "media_type": MEDIA_TYPES.get(doc_type, "application/octet-stream"),
            "filename": row["original_filename"] or resolved.name,
        }

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    async def _find_file(
        self, user_id: str, sha256: str, category: str
    ) -> dict | None:
        """去重判定（SQL 见 storage/file_repository.py 的 `find_by_content`）。"""
        async with self._session() as session:
            return await self.repository.find_by_content(
                session, user_id=user_id, sha256=sha256, category=category
            )

    async def _attach_file(
        self, notebook_id: str, file_id: uuid.UUID, display_name: str
    ) -> None:
        async with self._session() as session:
            await self.repository.attach(
                session,
                notebook_id=uuid.UUID(notebook_id),
                file_id=file_id,
                display_name=display_name,
                now=datetime.utcnow(),
            )

    async def _touch_notebook(self, notebook_id: str) -> None:
        async with self._session() as session:
            await self.notebook_service.touch(
                session, uuid.UUID(notebook_id), datetime.utcnow()
            )

    def _remove_stored_file(self, file_path: str | Path | None) -> None:
        """删存储目录内的原文件与它的页图目录（实现见 services/file_store.py）。

        名字保留：调用方（上传失败回滚、引用归零、账户注销）本来就在描述「把这份
        文件的东西删掉」，现在多带一层 `pages/{file_id}/` 是补齐，不是改名。
        """
        remove_file_artifacts(file_path, self.file_store_dir)


def _uuid_or_none(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


# 进程级单例：无状态，HTTP 层直接复用
file_service = FileService(notebook_service=notebook_service)


# ----------------------------------------------------------------------
# 孤儿文件清扫
# ----------------------------------------------------------------------

# 上传中途的文件不能被误删，所以只清「超过这个时间还没入库」的
ORPHAN_MIN_AGE_SECONDS = 3600

# 清扫是模块级函数（启动时调用），没有 service 实例可用；仓库无状态，这里一个够用
_files = FileRepository()


async def sweep_orphan_files(
    *, min_age_seconds: int = ORPHAN_MIN_AGE_SECONDS, file_store_dir: Path | str | None = None
) -> int:
    """删掉存储目录里没有任何 files 行引用的文件**与页图目录**，返回删除数量。

    为什么需要它：PyMuPDF 在 `fitz.open()` 抛格式异常时**不会释放内部文件句柄**，
    于是上传失败后的 `unlink()` 在 Windows 上抛 WinError 32（文件被占用），被
    `_remove_stored_file` 的 `except OSError` 吞掉——文件就永远留在了磁盘上，
    而 API 层已经没有任何入口能删它（files 表里没有对应行）。

    页图目录同理，而且它的漏法更隐蔽：图比原文深一层，落盘成功但写库失败时，
    `files` 行回了滚、`pages/{file_id}/` 已经躺在盘上——只扫顶层的清扫永远看不到它。
    所以这里**再扫一遍 `pages/` 下的子目录**：子目录名是合法 UUID 但库里没有这一行
    （或者根本不是 UUID）就整目录删；名字不是 UUID 的不动，避免误删人工放的目录。

    启动时扫一遍是最省事、也最不容易漏的兜底：不管当时删没删掉，重启就清干净。
    """
    import time

    import shutil

    store = Path(file_store_dir) if file_store_dir is not None else Path(FILE_STORE_DIR)
    if not store.is_dir():
        return 0

    async with get_session() as session:
        known = await _files.all_file_ids(session)

    now = time.time()

    # 库里一行 files 都没有、磁盘上却有东西：这不是「全是孤儿」，而是**库和目录不是
    # 一对**（换了库/连错了库/本地库还是空的）。这时清扫必须停手。
    #
    # 踩过的坑（2026-12-02）：本地形态用空 SQLite 起服务，目录却还是共享 PostgreSQL
    # 那份，启动清扫把 43 个原文件连同页图目录一起删了。判据只有「这一行在不在本库」，
    # 它不知道别的库还引用着这些文件。
    if not known and any(store.iterdir()):
        logger.warning(
            "orphan_file_sweep_skipped_empty_db",
            store=str(store),
            reason="库里没有任何 files 行，磁盘却有文件；库和目录可能不是一对",
        )
        return 0

    removed = 0
    for path in store.iterdir():
        if path.is_dir():
            removed += _sweep_page_image_dirs(path, known, now, min_age_seconds)
            continue
        try:
            stem = uuid.UUID(path.stem)
        except ValueError:
            continue  # 非 UUID 命名的东西不动，避免误删人工放进去的文件
        if stem in known:
            continue
        try:
            if now - path.stat().st_mtime < min_age_seconds:
                continue  # 可能正在上传，跳过
            path.unlink()
            removed += 1
            logger.info("orphan_file_swept", file_path=str(path))
        except OSError as exc:
            logger.warning("orphan_file_sweep_failed", file_path=str(path), error=str(exc))
    return removed


def _sweep_page_image_dirs(
    directory: Path, known: set, now: float, min_age_seconds: int
) -> int:
    """扫 `pages/` 下的一层子目录，返回删掉的个数。

    只认 `pages/` 这一层：其它顶层目录（有人手工放的东西）一律不动。
    """
    import shutil

    if directory.name != PAGE_IMAGE_SUBDIR:
        return 0

    removed = 0
    for child in directory.iterdir():
        if not child.is_dir():
            continue
        try:
            file_id = uuid.UUID(child.name)
        except ValueError:
            continue  # 不是 UUID 的目录不动，同顶层的口径
        if file_id in known:
            continue
        try:
            if now - child.stat().st_mtime < min_age_seconds:
                continue  # 可能正在上传，跳过
            shutil.rmtree(child)
            removed += 1
            logger.info("orphan_page_images_swept", directory=str(child))
        except OSError as exc:
            logger.warning(
                "orphan_page_images_sweep_failed",
                directory=str(child),
                error=str(exc),
            )
    return removed
