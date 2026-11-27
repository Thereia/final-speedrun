"""试卷切题（多模态）：逐页渲图 → 视觉模型 → 逐页落库 → 跨页合并（P2 §4）。

## 两条路并存（都幂等，不需要租约）

```
① 上传成功后：asyncio.create_task(切题)     ← 不阻塞上传响应
② 出题时：发现 exam_layout IS NULL → 现场补切（每次最多 2 份，§4.1）
```

切题本身是幂等的，所以不需要租约：重切先删该卷旧题再写；崩了靠逐页状态只补未完成的
页；两个执行者同时切也只是都删都写，`UNIQUE (file_id, number, sub_number)` 保证不出
双份题。

## 逐页结果必须落库（这条最贵，别删）

`exam_page_extractions.questions`（jsonb）存的是模型那一页输出的**原始 questions 数组**。
只存状态不存结果时「续跑」是假的：

    kill 在第 3 页 → 重启只补 3、4 页
    → 1、2 页的题只存在死进程的内存里，没了
    → 最终题库只有后半卷，而 exam_layout 写着 by_question，不报错

配套的是**每页一个事务**：写完该页立刻 commit，被杀时已完成的页不会丢。合并那一步从
数据库读所有页的结果（不是从内存），所以「续跑」和「一次跑完」走的是同一段代码。

## 布局三态与「最终」

`files.exam_layout`：NULL（还没切过 / 还没切完）、`by_question`、`by_page`。

- 全部页 `ok` 且合并出至少 1 道题 → `by_question`
- **任何一页最终不是 `ok`**（`retry_count >= RETRY_LIMIT`）→ `by_page`。不能是「成功页
  == 0 才降级」：那样 4 页坏 1 页的卷子会带着缺一个大题进半成品题库，还不报错
- 还有页没到最终（失败但还能重试、或预算用完）→ **什么都不写**，layout 保持原样。
  这条是「续跑」的另一半：第一次跑第 2 页失败时若立刻判 `by_page`，重跑就再也不会
  试它了

## 跨页合并是字段级的

答案跨页同号是探针唯一实测到的跨页形状（`9942df26` 大题三 (2) 被拆成 p3 的 `(2) 20 分`
与 p4 的 `(2) 10 分。`，两半同号）。所以：

    stem   = 页序第一个非空
    answer = 按页序拼接（两半都要留下）
    page_from / page_to = min / max

「保留页序靠前的那条」会把后半段答案直接丢掉。答案片段找不到同号题（本页只有答案、
题干在已删的页上）就丢弃并记 `exam_orphan_answer`：`stem` 是 NOT NULL，硬插会造幽灵题。

## 内容寻址去重的连带事实

`file_service.upload` 按 `(user, sha256, category)` 查重，命中就「不落盘、不解析」。
所以**重新上传同一份卷不会重切**——这也是「存量 6 份靠出题兜底懒切」成立的原因。
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from datetime import datetime, timezone

import structlog
from sqlalchemy import text

from services import exam_vision
from storage.database import get_session

logger = structlog.get_logger()

# 渲染分辨率（dpi）。**定死 100**：150dpi 的真卷页实测把 8000 token 全花在思考上、
# 正文 0 字；100dpi 的同一页 30.9s / 6134 token / 输出合法 JSON。
DPI = 100

# 每页预算（秒）：实测 31s，留三倍余量
PAGE_BUDGET_S = 120.0

# 整卷预算（秒）：4 页在并发 3 下约 62s，300 是「网关慢三倍」的兜底
WHOLE_BUDGET_S = 300.0

# 并发：复用 file_points_service 的进程级信号量（同一个语义：一次最多 3 个模型调用，
# 新开一个只会让两个模块各自以为自己守住了上游配额）
EXTRACT_CONCURRENCY = 3

# 一页最多试几次：`retry_count >= RETRY_LIMIT` 就是「最终失败」（整卷退回按页）。
# 取 2 而不是 3：一页反复读不出来说明这页模型读不了，再试只是在烧钱；而 1 次对偶发
# 429 太狠。
RETRY_LIMIT = 2

# 出题兜底每次最多切几份卷（§4.1）：6 份存量卷共 23 页，并发 3 × 31s ≈ 238s，而
# 出题预算只有 300s，还要留给分类与出题。2 份约 8–12 页 ≈ 100–120s。
LAZY_FILES_PER_RUN = 2

# 懒切时整卷预算最多用到剩余预算的一半：剩下的要留给分类与出题
LAZY_BUDGET_SHARE = 0.5

STATUS_OK = "ok"
STATUS_EMPTY = "empty"
STATUS_FAILED = "failed"

LAYOUT_BY_QUESTION = "by_question"
LAYOUT_BY_PAGE = "by_page"

# 别的模块（出题路径）要按名字判「这卷按题出还是按页出」：常量名带 EXAM_ 前缀是为了
# 在 import 处一眼看出它是 `files.exam_layout` 的取值，不是任意字符串
EXAM_LAYOUT_BY_QUESTION = LAYOUT_BY_QUESTION
EXAM_LAYOUT_BY_PAGE = LAYOUT_BY_PAGE

# 逐页 prompt（P2 §4.3）。规则 2 与规则 3 都是实测/评审加出来的，改的时候看清楚：
# - 规则 2：一页从大题中间开始时模型会自己重新编号，撞上第 1 页的 number 就被合并逻辑
#   吞掉（这批语料侥幸 0 例，换一批就撞）
# - 规则 3：第一版 prompt 把大题题干混进了每个小问的 stem
_PAGE_PROMPT = """这是一份中文试卷的第 {n} 页（共 {total} 页）。看图读字，输出 JSON：

{{"page_role":"questions|answers|mixed|other",
 "questions":[{{"number":1,"sub":1,"stem":"…","answer":null,"cross_page":false}}]}}

上下文：上一页最后一道题是 number={prev_number}, sub={prev_sub}。

规则：
1. number = 大题号（一→1，二→2）；sub = 小问号；整大题无小问时 sub=0
2. 本页若从某个大题的中间开始，沿用上一页的 number，不要重新编号
3. stem 只抄该小问自己的题干，不要带大题标题、不要带上一小问的内容
4. 本页含「参考答案 / 评分标准 / 解答」区段时，把内容填进同题号的 answer；
   这些不是新题目
5. 跨页的题：本页只有半截时照抄本页可见部分，cross_page=true
6. 纯答案页返回 page_role="answers" 且 questions 为空
7. 没有题目就返回空数组。不要编造页面上没有的内容。只输出 JSON。"""

# 大题号 → 中文序数（label 回退用）。模型的输出 schema 里没有 label（prompt 只问
# number/sub），所以写入时自己合成一个；`三、` 与 `三.` 都是原始写法，这里取顿号。
_CN_NUMERALS = "一二三四五六七八九十"


def _label_for(number: int, label: str | None = None) -> str:
    """大题号 → `label` 列的值（`三、`）。模型给了原始写法就用它。"""
    if label:
        return label.strip()[:20] or f"{number}、"
    if 1 <= number <= len(_CN_NUMERALS):
        return f"{_CN_NUMERALS[number - 1]}、"
    return f"{number}、"


def _as_int(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def normalize_questions(
    raw: object, *, page_number: int, previous: tuple[int, int] | None
) -> list[dict]:
    """模型那一页的输出 → 一页的 pieces（纯函数，可单测）。

    只做**形状**归一，不合并、不去重：合并要跨页，放在 `merge_pages` 里。

    `raw` 两种形状都收：模型的整份 payload（`{"page_role":…,"questions":[…]}`）与
    `questions` 数组本身。它们来路不同——前者是刚解析出来的输出，后者是从库里读回来
    的那一页结果。

    `previous` 是上一页最后一道题的 `(number, sub)`：本页有答案片段却没给 number 时
    沿用它（模型偶尔只回 stem/answer）。给了 number 就信模型（规则 2 要它自己沿用，
    但它也可能真的换了大题）。
    """
    if isinstance(raw, list):
        questions = raw
    elif isinstance(raw, dict):
        questions = raw.get("questions")
    else:
        questions = None
    pieces: list[dict] = []
    for item in questions or []:
        if not isinstance(item, dict):
            continue
        number = _as_int(item.get("number"))
        sub = _as_int(item.get("sub"))
        stem = str(item.get("stem") or "").strip()
        answer = str(item.get("answer") or "").strip()
        if number is None:
            # 没给大题号：只有「接着上一页」这一种合理解释
            if previous is None:
                continue
            number = previous[0]
        if number <= 0:
            continue
        if sub is None:
            sub = previous[1] if previous else 0
        if sub < 0:
            sub = 0
        if not stem and not answer:
            continue
        pieces.append(
            {
                "page_number": page_number,
                "number": number,
                "sub": sub,
                "label": _label_for(number, item.get("label")),
                "stem": stem,
                "answer": answer or None,
                "cross_page": bool(item.get("cross_page")),
            }
        )
    return pieces


def merge_pages(pages: list[dict]) -> list[dict]:
    """跨页合并（纯函数）：按页序把同 `(number, sub)` 的片段**字段级**拼起来。

    `pages` 是 `[{"page_number": int, "questions": [...模型原始输出...]}]`，必须已按页序
    排好（调用方从库里 `ORDER BY page_number` 读）。

    Returns:
        `[{"number", "sub_number", "label", "stem", "answer", "page_from", "page_to"}]`，
        按 `(number, sub_number)` 排序。**丢弃**没有任何题干片段的组（答案是孤儿）。
    """
    groups: dict[tuple[int, int], list[dict]] = {}
    order: list[tuple[int, int]] = []
    previous: tuple[int, int] | None = None

    for page in pages:
        page_number = int(page["page_number"])
        pieces = normalize_questions(
            page.get("questions"), page_number=page_number, previous=previous
        )
        for piece in pieces:
            key = (piece["number"], piece["sub"])
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(piece)
            previous = key

    merged: list[dict] = []
    for key in sorted(groups):
        group = groups[key]
        stems = [piece for piece in group if piece["stem"]]
        if not stems:
            # 本页只有答案、题干在别处（或被丢弃的页上）：硬插会造一道空壳题。
            # `stem` 是 NOT NULL，所以这里只能丢，但必须留下痕迹。
            logger.warning(
                "exam_orphan_answer",
                number=key[0],
                sub=key[1],
                pages=[piece["page_number"] for piece in group],
            )
            continue

        first = stems[0]
        answers: list[str] = []
        for piece in group:
            if piece["answer"] and piece["answer"] not in answers:
                answers.append(piece["answer"])

        if len(stems) > 1 and all(not piece["cross_page"] for piece in stems):
            # 同号重复且两边都不自称跨页：多半个题被切成了两段。保留页序靠前的那条
            # （字段级合并就是这么做的），但要让「这份卷有重复题号」可观测
            logger.warning(
                "exam_duplicate_question",
                number=key[0],
                sub=key[1],
                kept_page=first["page_number"],
                dropped_page=[piece["page_number"] for piece in stems[1:]],
            )

        merged.append(
            {
                "number": key[0],
                "sub_number": key[1],
                "label": first["label"],
                "stem": first["stem"],
                "answer": "\n".join(answers) if answers else None,
                "page_from": min(piece["page_number"] for piece in group),
                "page_to": max(piece["page_number"] for piece in group),
            }
        )
    return merged


def _page_deadline(whole_deadline: float) -> float:
    """这一页的预算：整卷终点与「现在 + 每页预算」取小。"""
    return min(whole_deadline, time.monotonic() + PAGE_BUDGET_S)


def _stored_questions(value: object) -> list:
    """库里的 `questions`（jsonb）→ Python 列表。

    裸 `text()` 查询没有列类型信息，asyncpg 把 jsonb 原样给回**字符串**；直接当 list
    用会在合并那一步静默得到「这一页没有题」，然后整卷退回按页——不报错，看起来像
    「模型没读出题」。
    """
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def _parse_payload(content: str | None) -> dict:
    """模型正文 → dict；拿不到就说清楚是哪一种拿不到。

    **正文可能是 None**（思考烧光预算时 `finish_reason='length'` 且 content 为 None），
    所以判空必须写 `content is None or not content.strip()`。
    """
    if content is None or not content.strip():
        raise ValueError("视觉返回空正文")
    body = content.strip()
    # 模型偶尔把 JSON 包在 ```json 里
    if body.startswith("```"):
        body = body.strip("`")
        if body.startswith("json"):
            body = body[4:]
        body = body.strip()
    payload = json.loads(body)
    if not isinstance(payload, dict):
        raise ValueError("视觉返回的不是 JSON 对象")
    return payload


class PdfPageRenderer:
    """按页渲图（生产用）：`page.get_pixmap(dpi=100).tobytes("png")`。

    为什么不用 S2 的 `page_images`：S2 只抽「判定为图」的对象，电子试卷常常没有图，
    它的过滤还会丢重复背景。切题要的是**整页**渲染，按需渲一次就好，不落盘。
    """

    def __init__(self, dpi: int = DPI) -> None:
        self.dpi = int(dpi)

    def open(self, path: str) -> "PdfDocument":
        return PdfDocument(path, dpi=self.dpi)


class PdfDocument:
    """一份打开着的 PDF；`with` 出来用，退出即关（PyMuPDF 不关会占着文件句柄）。"""

    def __init__(self, path: str, *, dpi: int) -> None:
        import pymupdf as fitz

        self._doc = fitz.open(path)
        self._dpi = dpi

    def __enter__(self) -> "PdfDocument":
        return self

    def __exit__(self, *_exc) -> None:
        self._doc.close()

    @property
    def count(self) -> int:
        return len(self._doc)

    def render(self, page_number: int) -> bytes:
        """渲第 `page_number` 页（1 起）。"""
        return self._doc[page_number - 1].get_pixmap(dpi=self._dpi).tobytes("png")


class ExamSplitService:
    """一份试卷的切题与合并。"""

    def __init__(self, session_factory=get_session, *, renderer=None) -> None:
        self._session = session_factory
        # 可注入：测试把「渲图」换成读一份 fixture PNG，于是整条链（调用/解析/合并/
        # 落库）都是真的，只有模型和像素来源是替身
        self._renderer = renderer or PdfPageRenderer()

    # ------------------------------------------------------------------
    # 入口
    # ------------------------------------------------------------------

    async def ensure_split(
        self, *, file_id: str, deadline_at: float | None = None
    ) -> str | None:
        """切一份卷并把布局写进 `files.exam_layout`。

        Returns:
            最终布局（`by_question` / `by_page`）；**还没到最终**（有页失败但还能重试、
            或视觉不可用）时返回 None——那种情况下什么都没写，下次还该再试。
        """
        fid = _uuid_or_none(file_id)
        if fid is None:
            return None
        deadline = (
            deadline_at if deadline_at is not None else time.monotonic() + WHOLE_BUDGET_S
        )

        row = await self._load_file(fid)
        if row is None:
            return None
        if (row["doc_type"] or "").lower() != "pdf":
            # 只有 PDF 能按页渲图；DOCX 试卷维持按页读原文的现状
            logger.info("exam_split_not_pdf", file_id=str(fid), doc_type=row["doc_type"])
            await self._write_layout(fid, LAYOUT_BY_PAGE)
            return LAYOUT_BY_PAGE

        if not await exam_vision.vision_available(deadline_at=deadline):
            # 视觉不可用的**部署级**状态，不是这份卷的属性：什么都不写，配好了再来
            logger.info("exam_split_skipped_no_vision", file_id=str(fid))
            return None

        started_at = time.monotonic()
        states = await self._load_pages(fid)
        try:
            with self._renderer.open(row["file_path"]) as document:
                total = document.count
                if total <= 0:
                    logger.warning("exam_split_empty_pdf", file_id=str(fid))
                    await self._write_layout(fid, LAYOUT_BY_PAGE)
                    return LAYOUT_BY_PAGE
                await self._extract_pages(
                    fid, document, states=states, total=total, deadline_at=deadline
                )
        except FileNotFoundError:
            logger.warning("exam_split_no_file", file_id=str(fid))
            return None
        except Exception as exc:  # noqa: BLE001 —— 一份卷坏了不该带走整次出题
            logger.error("exam_split_failed", file_id=str(fid), error=str(exc)[:200])
            return None

        layout = await self._merge_and_store(fid, expected_pages=total)
        logger.info(
            "exam_split_done",
            file_id=str(fid),
            layout=layout,
            pages=total,
            duration_ms=int((time.monotonic() - started_at) * 1000),
        )
        return layout

    async def ensure_split_for_quiz(
        self, *, file_ids: list[str], deadline_at: float
    ) -> dict[str, str]:
        """出题兜底：给还没切过的卷现场补切，**每次最多 2 份**（§4.1）。

        Returns:
            `{file_id: layout}`，只包含这次真正切出结论的卷。没切到的（超出份数上限、
            视觉不可用、预算用完）不在里面，调用方按 `by_page` 处理。
        """
        candidates = [
            str(file_id)
            for file_id, layout in (await self._layouts(file_ids)).items()
            if layout is None
        ]
        if not candidates:
            return {}
        if not await exam_vision.vision_available(deadline_at=deadline_at):
            return {}

        remaining = deadline_at - time.monotonic()
        # 整卷预算最多用剩余的一半：剩下的要留给分类与出题
        budget = time.monotonic() + max(0.0, remaining * LAZY_BUDGET_SHARE)
        layouts: dict[str, str] = {}
        for file_id in candidates[:LAZY_FILES_PER_RUN]:
            if time.monotonic() >= budget:
                logger.info("exam_split_lazy_out_of_budget", file_id=file_id)
                break
            layout = await self.ensure_split(file_id=file_id, deadline_at=budget)
            if layout:
                layouts[file_id] = layout
        logger.info(
            "exam_split_lazy",
            candidates=len(candidates),
            split=len(layouts),
            skipped=max(0, len(candidates) - len(layouts)),
        )
        return layouts

    # ------------------------------------------------------------------
    # 逐页
    # ------------------------------------------------------------------

    async def _extract_pages(
        self,
        file_id: uuid.UUID,
        document,
        *,
        states: dict[int, dict],
        total: int,
        deadline_at: float,
    ) -> None:
        """只处理「还不是 ok」的页；每页一个事务（见模块 docstring）。

        页之间共享一个全局信号量（`EXTRACT_CONCURRENCY`），`gather(return_exceptions=True)`：
        一页炸掉只影响它自己，其余页照常落库——「续跑」靠的正是「已完成的不丢」。
        """
        from services.file_points_service import _extraction_semaphore

        semaphore = _extraction_semaphore()
        # 已经**读完**的页不再调模型：`ok` 有题，`empty` 读到了但这页本来没题。
        # 两者都是「这一页的结果已经落库」，重跑只该补没读完的页
        todo = [
            page_number
            for page_number in range(1, total + 1)
            if states.get(page_number, {}).get("status") not in (STATUS_OK, STATUS_EMPTY)
            and int(states.get(page_number, {}).get("retry_count") or 0) < RETRY_LIMIT
        ]
        logger.info(
            "exam_split_pages",
            file_id=str(file_id),
            total=total,
            pending=len(todo),
            skipped=total - len(todo),
        )

        async def _one(page_number: int) -> None:
            async with semaphore:
                await self._extract_page(
                    file_id,
                    document,
                    page_number=page_number,
                    total=total,
                    previous=_previous_state(states, page_number),
                    retry_count=int(
                        states.get(page_number, {}).get("retry_count") or 0
                    ),
                    deadline_at=deadline_at,
                )

        await asyncio.gather(*(_one(n) for n in todo), return_exceptions=True)

    async def _extract_page(
        self,
        file_id: uuid.UUID,
        document,
        *,
        page_number: int,
        total: int,
        previous: tuple[int, int] | None,
        retry_count: int,
        deadline_at: float,
    ) -> None:
        """单页：渲图 → 调模型 → 解析（坏 JSON 重试 1 次）→ 一个事务落下这一页。"""
        prompt = _PAGE_PROMPT.format(
            n=page_number,
            total=total,
            prev_number=previous[0] if previous else "null",
            prev_sub=previous[1] if previous else "null",
        )
        png = document.render(page_number)

        payload: dict | None = None
        error: str | None = None
        for attempt in (1, 2):
            try:
                content, finish_reason = await exam_vision.ask_json(
                    png,
                    prompt,
                    # 一张卷 = 一个网关会话：同一份卷的每一页共用这个标识，
                    # 转发通道（opencode zen）靠它路由，缺了直接 400
                    session_id=f"exam-{file_id}",
                    deadline_at=_page_deadline(deadline_at),
                )
                payload = _parse_payload(content)
                logger.info(
                    "exam_split_page",
                    file_id=str(file_id),
                    page=page_number,
                    attempt=attempt,
                    finish_reason=finish_reason,
                    questions=len(payload.get("questions") or []),
                )
                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 —— 一页的失败不该带走整卷
                error = str(exc)[:200]
                logger.warning(
                    "exam_split_page_failed",
                    file_id=str(file_id),
                    page=page_number,
                    attempt=attempt,
                    error=error,
                )
                payload = None

        if payload is None:
            await self._write_page(
                file_id,
                page_number,
                status=STATUS_FAILED,
                page_role=None,
                questions=None,
                retry_count=retry_count + 1,
                error=error,
            )
            return

        questions = payload.get("questions")
        page_role = str(payload.get("page_role") or "").strip() or None
        if not isinstance(questions, list):
            questions = []
        # 整页没有题（纯答案页 / 空白页）是 `empty`，不是 `ok`：合并时「全页空」要能
        # 判成「视觉什么都没读出来」，与「读到了、这一页确实没题」是一件事的两种说法，
        # 所以这里用 empty 表达后者，ok 只留给真有题的页
        status = STATUS_OK if questions else STATUS_EMPTY
        await self._write_page(
            file_id,
            page_number,
            status=status,
            page_role=page_role,
            questions=questions,
            retry_count=retry_count,
            error=None,
        )

    async def _write_page(
        self,
        file_id: uuid.UUID,
        page_number: int,
        *,
        status: str,
        page_role: str | None,
        questions: list | None,
        retry_count: int,
        error: str | None,
    ) -> None:
        """**一个事务**写这一页。写完就提交，被杀时已完成的页不会丢。"""
        async with self._session() as session:
            await session.execute(
                text(
                    """
                    INSERT INTO exam_page_extractions
                        (file_id, page_number, status, page_role, questions,
                         retry_count, extracted_at, error_message)
                    VALUES (:file_id, :page_number, :status, :page_role,
                            CAST(:questions AS jsonb), :retry_count, :extracted_at,
                            :error_message)
                    ON CONFLICT (file_id, page_number) DO UPDATE SET
                        status = EXCLUDED.status,
                        page_role = EXCLUDED.page_role,
                        questions = EXCLUDED.questions,
                        retry_count = EXCLUDED.retry_count,
                        extracted_at = EXCLUDED.extracted_at,
                        error_message = EXCLUDED.error_message
                    """
                ),
                {
                    "file_id": file_id,
                    "page_number": int(page_number),
                    "status": status,
                    "page_role": page_role,
                    "questions": (
                        None
                        if questions is None
                        else json.dumps(questions, ensure_ascii=False)
                    ),
                    "retry_count": int(retry_count),
                    "extracted_at": datetime.now(timezone.utc),
                    "error_message": error,
                },
            )
            await session.commit()

    # ------------------------------------------------------------------
    # 合并与落库
    # ------------------------------------------------------------------

    async def _merge_and_store(
        self, file_id: uuid.UUID, *, expected_pages: int
    ) -> str | None:
        """一个事务：删旧题 → 插新题 → 删令牌 → 写布局。

        「删令牌」不是顺手：重切删旧题会级联删掉映射行，但 `exam_classifications` 还在，
        而它的指纹只看点集。不删的话重切一次就把这份卷的题库**静默打死**——新题永远不
        标，题目路径退化成页路径，直到点集变化为止。

        三种结局：

        - 全部页读完（`ok` / `empty`）且合并出题 → `by_question`
        - 有页**最终**失败（`retry_count >= RETRY_LIMIT`）→ `by_page`，旧题一并删掉
        - 还有页没读完（失败但还能重试、或预算用完）→ **什么都不写**，返回 None。
          这条是「续跑」的另一半：第一次跑第 2 页失败时若立刻判 by_page，重跑就再也
          不会试它；若立刻合并，题库就成了缺一大题的半卷

        Returns:
            写进去的布局；还没到最终时返回 None 且什么都不写。
        """
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT page_number, status, page_role, retry_count, questions
                          FROM exam_page_extractions
                         WHERE file_id = :file_id
                         ORDER BY page_number
                        """
                    ),
                    {"file_id": file_id},
                )
            ).mappings().all()

            pages = [dict(row) for row in rows]
            have = {int(page["page_number"]) for page in pages}
            missing = [
                number for number in range(1, expected_pages + 1) if number not in have
            ]
            failed = [page for page in pages if page["status"] == STATUS_FAILED]
            failed_final = [
                page
                for page in failed
                if int(page["retry_count"] or 0) >= RETRY_LIMIT
            ]

            if failed_final:
                # 一页坏就整卷退回按页：不能带着缺一个大题的半成品进题库，也不报错
                await self._settle(session, file_id, [], LAYOUT_BY_PAGE)
                await session.commit()
                logger.warning(
                    "exam_vision_failed",
                    file_id=str(file_id),
                    failed_pages=[int(page["page_number"]) for page in failed_final][:5],
                )
                return LAYOUT_BY_PAGE

            if failed or missing:
                # 还有页能重试 / 还没切到：不是最终，什么都不写
                logger.info(
                    "exam_split_incomplete",
                    file_id=str(file_id),
                    failed=[int(page["page_number"]) for page in failed][:5],
                    missing=missing[:5],
                )
                return None

            merged = merge_pages(
                [
                    {
                        "page_number": page["page_number"],
                        "questions": _stored_questions(page["questions"]),
                    }
                    for page in pages
                ]
            )
            if not merged:
                # 一页有题的都没有（全是纯答案页 / 空白页）：整卷按页
                await self._settle(session, file_id, [], LAYOUT_BY_PAGE)
                await session.commit()
                logger.warning(
                    "exam_vision_failed", file_id=str(file_id), reason="no_questions"
                )
                return LAYOUT_BY_PAGE

            await self._settle(session, file_id, merged, LAYOUT_BY_QUESTION)
            await session.commit()

        logger.info(
            "exam_questions_stored", file_id=str(file_id), questions=len(merged)
        )
        return LAYOUT_BY_QUESTION

    async def _settle(self, session, file_id: uuid.UUID, rows: list[dict], layout: str):
        """同一个事务里换题 + 清令牌 + 写布局（三个写入必须一起成立）。

        **开头抢一把按文件的 advisory lock**（`pg_advisory_xact_lock(hashtext(file_id))`）：
        两条路（上传后台切 / 出题兜底切）会同时切同一份卷，而重切是「先删后插」。
        没有这把锁时第二个事务的 INSERT 会先被第一个挡住、等它提交后再撞
        `uq_exam_questions_file_number_sub`——用户看到的是「出题失败」，日志里是一条
        唯一约束冲突。

        这把锁**不是租约**：它只覆盖写库这几毫秒（模型调用早在事务外跑完了），
        用来让两个执行者的「删 + 插」不交错，不是用来表达「谁在负责这份卷」。
        """
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": str(file_id)},
        )
        await self._replace_questions(session, file_id, rows)
        await session.execute(
            text("DELETE FROM exam_classifications WHERE file_id = :file_id"),
            {"file_id": file_id},
        )
        await session.execute(
            text("UPDATE files SET exam_layout = :layout WHERE id = :file_id"),
            {"layout": layout, "file_id": file_id},
        )

    async def _replace_questions(self, session, file_id: uuid.UUID, rows: list[dict]):
        """删该卷旧题再插新题（同一事务）。重切幂等靠的就是这一删。"""
        await session.execute(
            text("DELETE FROM exam_questions WHERE file_id = :file_id"),
            {"file_id": file_id},
        )
        if not rows:
            return
        now = datetime.now(timezone.utc)
        await session.execute(
            text(
                """
                INSERT INTO exam_questions
                    (id, file_id, number, label, sub_number, stem, answer,
                     page_from, page_to, created_at)
                VALUES (:id, :file_id, :number, :label, :sub_number, :stem, :answer,
                        :page_from, :page_to, :created_at)
                """
            ),
            [
                {
                    "id": uuid.uuid4(),
                    "file_id": file_id,
                    "number": row["number"],
                    "label": row["label"],
                    "sub_number": row["sub_number"],
                    "stem": row["stem"],
                    "answer": row["answer"],
                    "page_from": row["page_from"],
                    "page_to": row["page_to"],
                    "created_at": now,
                }
                for row in rows
            ],
        )

    # ------------------------------------------------------------------
    # 读
    # ------------------------------------------------------------------

    async def _load_file(self, file_id: uuid.UUID) -> dict | None:
        async with self._session() as session:
            row = (
                await session.execute(
                    text(
                        "SELECT id, file_path, doc_type, exam_layout FROM files "
                        "WHERE id = :file_id"
                    ),
                    {"file_id": file_id},
                )
            ).mappings().first()
        return dict(row) if row else None

    async def _load_pages(self, file_id: uuid.UUID) -> dict[int, dict]:
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT page_number, status, page_role, retry_count, questions "
                        "FROM exam_page_extractions WHERE file_id = :file_id"
                    ),
                    {"file_id": file_id},
                )
            ).mappings().all()
        return {int(row["page_number"]): dict(row) for row in rows}

    async def _layouts(self, file_ids: list[str]) -> dict[str, str | None]:
        """这批文件的布局（不在库里的文件不出现在结果里）。"""
        ids = [uuid.UUID(str(file_id)) for file_id in file_ids]
        if not ids:
            return {}
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT id, exam_layout FROM files WHERE id = ANY(:ids)"
                    ),
                    {"ids": ids},
                )
            ).all()
        return {str(row[0]): row[1] for row in rows}

    async def _write_layout(self, file_id: uuid.UUID, layout: str) -> None:
        async with self._session() as session:
            await session.execute(
                text("UPDATE files SET exam_layout = :layout WHERE id = :file_id"),
                {"layout": layout, "file_id": file_id},
            )
            await session.commit()


def _previous_state(states: dict[int, dict], page_number: int) -> tuple[int, int] | None:
    """上一页最后一道题的 `(number, sub)`：翻页续号的上下文。

    上一页这一轮还没切（`questions` 是 NULL，即状态只是 failed / 没跑过）时给 None：
    这时模型只能自己编号，比猜一个错的号更安全（猜错会被合并逻辑并到别的题上）。
    """
    previous = states.get(page_number - 1) or {}
    questions = _stored_questions(previous.get("questions"))
    if not questions:
        return None
    last = questions[-1]
    if not isinstance(last, dict):
        return None
    number = _as_int(last.get("number"))
    sub = _as_int(last.get("sub"))
    if number is None:
        return None
    return (number, sub if sub is not None else 0)


def _uuid_or_none(value: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


# ----------------------------------------------------------------------
# 后台切题：上传成功后由 file_service 排期（不阻塞上传响应）
# ----------------------------------------------------------------------

# 任务对象的**强引用**。`asyncio` 只对任务持弱引用，没有别的引用时可能跑到一半被
# GC 回收（`quiz_generation_worker.py` 已经栽过一次）。完成后由 done 回调摘掉。
_BACKGROUND_TASKS: set[asyncio.Task] = set()


def _log_task_result(task: asyncio.Task) -> None:
    """done 回调：摘引用 + 取异常落日志（AGENTS.md 契约 6）。

    **必须 `task.exception()`**：后台任务没人 await，不取一次的话异常既不打印也不
    传播，只剩 asyncio 的 "Task exception was never retrieved"，排障要的那条日志没了。
    """
    _BACKGROUND_TASKS.discard(task)
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logger.exception("exam_split_crashed", error=str(error))


def schedule_split(
    file_id: str, *, session_factory=None, deadline_at: float | None = None
) -> asyncio.Task | None:
    """上传成功后把切题排到后台，立刻返回。

    视觉没配时**连任务都不建**：那是最常见的一种部署形态（没有视觉模型），排一个
    必然什么都不做、却要读写一次库的任务只是噪音。

    没有事件循环（同步脚本里直接调）时不炸，只记一条 warning：切题还有出题兜底那条路。
    """
    if not exam_vision.configured():
        return None
    try:
        task = asyncio.create_task(
            _split_in_background(
                file_id, session_factory=session_factory, deadline_at=deadline_at
            )
        )
    except RuntimeError:
        logger.warning("exam_split_not_scheduled", file_id=file_id)
        return None
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_log_task_result)
    return task


async def _split_in_background(
    file_id: str, *, session_factory=None, deadline_at: float | None
) -> None:
    """后台任务体：**自己开 session**（请求的 session 在响应结束时已经关了）。

    异常在这里落地一次（`logger.exception` 带栈），done 回调再取一次 `task.exception()`
    兜住「连这层都炸了」的情况。
    """
    try:
        service = ExamSplitService(session_factory or get_session)
        await service.ensure_split(file_id=file_id, deadline_at=deadline_at)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 —— 后台任务不能把异常留成一根静默的线索
        logger.exception("exam_split_crashed", file_id=str(file_id))
