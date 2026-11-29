"""笔记本级知识点：一本笔记里一个概念一行，文件只是证据来源（P1）。

## 这一层现在管什么

    notebook_knowledge_points   一个概念在一本笔记本里一行（UNIQUE (notebook_id, point_key)）
    knowledge_point_evidence   这个点在哪些块里出现过（一行一个 (点, 块)）
    notebook_knowledge_extractions  一份资料在一本笔记本里的提炼状态

归属是**笔记本**而不是文件。Q2 那套 `file_knowledge_*`（按文件存）解决不了三件事：
两份课件里的同一个概念是两条互不相认的行、出题只能按文件覆盖、同一份文件在两本
笔记本里的提炼状态会串。那两张旧表已由 `migrations/027` 删除（2026-11-27，删前均为
0 行），本文件里出现的 `file_knowledge_points` 只剩 `EXTRACT_STAGE` 那个日志标签。

**代价要写在明处**：`quiz_set_knowledge_points` 上那几个冗余列（file_id / section_idx /
page / chapter）在证据变化后可能过期。施工单 §2.4 明文接受，P1.5 再收敛成纯推导。
好处是本单的改动面从「改 6 个读者」缩回「改 1 处写入」。

## 三条不许退让的约定

1. **状态是 `(status, point_ids)` 两段，不是 `None` 或 `[]`。** 拿不到清单时 `status`
   说原因（`empty` / `no_text_layer` / `failed` / `gave_up`），`point_ids` 是空列表。
   旧版用 `None` 表示拿不到、用 `[]` 表示「提炼成功但没有点」——那两个返回值长得太像，
   调用方只要有一处把 `[]` 当失败，就会白烧一次模型调用。现在「能不能用」只看
   `status == "ok"`，没有第二种读法。
2. **上限按批算，不按单元算。** `_normalize_points` 里那条 `POINTS_PER_EXCERPT = 2`
   是**每个单元**（节 / 页）的封顶，它的 `_unit_key` 在无节路径上是 `(file_id, page)`。
   文件级的一批跨多页、甚至没有页码，套用它会**把一整批（甚至整份文件）压到 2 个
   点**。所以这里新写 `_normalize_file_points`，上限按每批的**片段数**算、
   每文件 `POINTS_PER_FILE`。
3. **预算是绝对时刻，不是每层自己的超时。** `deadline_at` 从调用方一路传到这里，
   再到每一批（`min(整批 deadline, now + 120)`）。**不用 `asyncio.wait_for`**：它会
   与外层预算打架（两层各算各的），而 `call_with_policy` 已经按 `deadline_at` 收敛
   并抛 `DeadlineExceeded`，穿下去就自然成立。

## 状态机

    （无记录）──提炼成功且有点──→ ok
        │              └─0 点─→ empty（不重试；读侧直接短路）
        ├──没有文字块───────────→ no_text_layer（终态，但指纹变了就作废）
        └──超时 / 网关错 / 坏 JSON─→ failed（retry_count+1；>=2 → gave_up）

`failed` 同时是**在途**状态：提炼开始时先把行写成 `failed` 并填 `batch_total`，
每完成一批刷 `batch_done`（卡片据此显示「正在整理（1/3）」）。选它是因为五个状态里
只有它同时说「还不是成功」和「可以重试」；进程中途崩掉留下的也正是这个状态，
下次出题自然重试。

## 指纹与终态的关系

`chunks_fingerprint` 是「这份文件现在是哪个形状」的可判断事实，口径只有一个
（`_chunk_fingerprint`）。读侧先比指纹、再按 `status` 短路：指纹不一致（含 NULL）
就等于「文件变了」，任何终态都作废。少了这一条，S4 删块就会被写成 `no_text_layer`，
之后补回块也**永久不再提炼**。

## 幂等

写入是**单事务里先 DELETE 证据再写**，所以同一份文件连跑两次条目集合一致。
删除只动「本笔记本 + 本文件」自己的证据行：一份文件可以被两本笔记本引用，
按 `chunk_id` 无差别删会把另一个笔记本的点挖空。

**串行化用事务级 advisory lock，不用行锁。** `_store` 在全局信号量之外（信号量只包住
模型调用），同一笔记本的两个文件可以并发写 + GC；GC 在 READ COMMITTED 下看不到另一个
事务未提交的证据，于是**共享点会被误删**。按笔记本加 `pg_advisory_xact_lock`
（`storage/database.py` 的建表锁是同一手法），只锁写库那几毫秒，不锁模型调用。
`SELECT FOR UPDATE` 一律不用：提炼期间模型调用可能几十秒，那段时间持有行锁正是 R1
拆掉的坑。
"""

from __future__ import annotations

import asyncio
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

import structlog
from sqlalchemy import text

from exceptions import DeadlineExceeded, UpstreamError, ValidationError
from services.exam_reference_service import reference_questions
from storage.database import get_session

logger = structlog.get_logger()

# ----------------------------------------------------------------------
# 常量：调它们是有意的，调完请回来改这里的一句话理由
# ----------------------------------------------------------------------

# 全局提炼并发上限。**是全局信号量，不是「每请求内部取 min」**：5 个并发的出题请求
# 各要提炼 1 份文件时，全局仍只有 3 个在跑。并发度按网关承受度定，不按 CPU 核数
# （提炼是网络调用，瓶颈在网关并发与配额）。
EXTRACT_CONCURRENCY = 3

# 每片段最多留几个知识点，与提炼 prompt 第 2 条约束（每片段最多 2 个）对齐。
POINTS_PER_FRAGMENT = 2

# 一批最多几个知识点。**按「模型答到的片段数」算**：`min(上限, 每片段 × 答到片段数)`。
#
# 这里曾经写死 6，注释的理由是「一批约 4000 字 ≈ 3 个 1500 字的片段」。那个前提是错的：
# `CHUNK_SIZE = 400 字`（parsers/base.py），4000 字的一批其实有约 10 个片段。实测
# （`docs/archive/reports/points-cap-measure.txt`）：8 块的 docx 模型给 16 个合规候选，被砍到 6 个——丢
# 62%，整份课件只剩 6 个知识点，Q3 的选点几乎没有余地；放开后 16 个全留，覆盖章节
# 从 0..5 变成 0..7，多出来的 10 条是第 6、7 节整节缺席的概念，不是前 6 条换写法。
#
# **分子是「模型答到的片段数」，不是「本批块数」**（曾经这里是后者，注释也那么写）。
# 用块数会允许「只答了 3 个片段却留 20 个点」——每片段 6.7 个，与 prompt 第 2 条
# 「每片段最多 2 个」直接冲突。按答到的片段数算，上限天然等于 prompt 允许的量。
#
# 代价（实测已知，接受）：单片段批的上限从 6 收到 2。一个 400 字的块吐 4 个点本来就是
# 过度提炼，收紧是对的；但这是唯一会让点数下降的形状，遇到时先看是不是模型在凑数。
#
# 20 是「一批塞太多」的上界：再多模型会开始凑数（同义改写充数），而 `POINTS_PER_FILE`
# 本来也会兜住整份文件的总量。实测两批都没碰到它（候选 16 与 2）。
POINTS_PER_BATCH_MAX = 20

# 整份文件最多几个知识点。10 批 × 20 = 200 是理论上限，压到 40：一张 5–10 题的套卡
# 用不完 40 个点，多出来的只是库里的行与详情页的滚动条。
POINTS_PER_FILE = 40

# 一批约多少字。4000 是 prompt 长度与「一次调用能读完」的折中：再大，模型会开始
# 挑着读；再小，批数翻倍、调用次数跟着翻倍。
BATCH_CHAR_BUDGET = 4000

# 每份文件最多提炼几批。超出截断并置 `truncated=true`（前端如实显示「仅前 10 批」）：
# 「覆盖全文」是有条件的——10 批 × 4000 字 ≈ 4 万字以内完整。
MAX_BATCHES = 10

# 单批的时间预算（秒）。与 `quiz_generation_service._EXTRACT_BUDGET_S` 同一个数量级
# 但更宽：一批的输入是一整批块（不再是 5 段），慢网关上的推理模型要给够。
BATCH_BUDGET_S = 120.0

# 连续失败几次就放弃自动重试。2 的取值理由：一次偶发（网关抖动、空正文）不值得
# 把一份文件判死，但第二次还失败就说明这份文件确实提炼不出来——再试只是每套题白烧
# 一次调用（plan §2.5）。
MAX_RETRIES = 2

STATUS_OK = "ok"
STATUS_EMPTY = "empty"
STATUS_NO_TEXT = "no_text_layer"
STATUS_FAILED = "failed"
STATUS_GAVE_UP = "gave_up"
# 只出现在读侧返回值里，从不落库：还没有任何状态行（这份资料没提炼过）
STATUS_MISSING = "missing"

# 一次提炼调用的 stage 名。与按套卡那条路径的 `knowledge_points` **分开**：
# 「第二套题不再提炼」这条验收就是看日志里有没有新的一批这个 stage。
# 这个名字与 Q2 那张已删的表同名，纯属历史沿用：它是**日志标签**，不碰任何表。
# 别为了「清理旧表名」把它改掉——验收脚本与测试都按这个字符串找调用。
EXTRACT_STAGE = "file_knowledge_points"

# 每份文件每次提炼用的会话标识（网关按会话复用上下文）。用文件 id 而不是随机值：
# 同一份文件重试时落在同一个会话里，且日志可回溯。
_SESSION_PREFIX = "file-points-"


# ----------------------------------------------------------------------
# 全局信号量
# ----------------------------------------------------------------------

# `asyncio.Semaphore` 会绑定到第一次 await 它的事件循环。模块级直接建一个的话，
# 第二个测试事件循环一进来就报「bound to a different event loop」——所以按循环重取。
# 同一个循环里始终是同一个对象，全局上限因此成立。
_semaphore: asyncio.Semaphore | None = None
_semaphore_loop: asyncio.AbstractEventLoop | None = None


def _extraction_semaphore() -> asyncio.Semaphore:
    global _semaphore, _semaphore_loop
    loop = asyncio.get_running_loop()
    if _semaphore is None or _semaphore_loop is not loop:
        _semaphore = asyncio.Semaphore(EXTRACT_CONCURRENCY)
        _semaphore_loop = loop
    return _semaphore


# ----------------------------------------------------------------------
# 纯函数：分批 / 归一化 / 合并（不碰库、不碰模型，单测直接打）
# ----------------------------------------------------------------------


@dataclass
class BatchPlan:
    """一份文件的分批结果。

    `truncated` 与 `batches` 一起返回而不是让调用方自己比：判断「超了 10 批」用的是
    截断前的批数，截断之后再比永远不成立。
    """

    batches: list[tuple[int, list[dict]]] = field(default_factory=list)
    truncated: bool = False

    @property
    def total(self) -> int:
        return len(self.batches)


def _merge_groups(groups: list[list[dict]]) -> list[list[dict]]:
    """把相邻的分组（节 / 单块）合并到约 `BATCH_CHAR_BUDGET` 字，切点落在组边界。

    分组合并而不是按字数硬切：节是一个完整语义单元，从一节中间切开会让模型看到
    「半节」，而它回的知识点会带着半句话。单组本身超预算时也单独成批——宁可一批
    超预算，也不要把一节劈开。
    """
    batches: list[list[dict]] = []
    current: list[dict] = []
    current_chars = 0
    for group in groups:
        chars = sum(len(chunk.get("content") or "") for chunk in group)
        if current and current_chars + chars > BATCH_CHAR_BUDGET:
            batches.append(current)
            current = list(group)
            current_chars = chars
            continue
        current.extend(group)
        current_chars += chars
    if current:
        batches.append(current)
    return batches


def _plan_batches(chunks: list[dict]) -> BatchPlan:
    """把一份文件的块分批：有节按节（相邻节合并），无节按块序累计。

    两种维度都取 4000 字 + 切点落在块边界：
    - 有节（DOCX / Markdown / S3 之后的 PDF）：按 `section_idx` 分组，相邻节合并
    - 无节（S3 之前的 PDF）：按 `chunk_index` 顺序累计

    `chunks` 必须已按文档序排好（`_load_chunks` 的 ORDER BY 保证）。
    """
    if not chunks:
        return BatchPlan()

    if any(chunk.get("section_idx") is not None for chunk in chunks):
        groups: list[list[dict]] = []
        for chunk in chunks:
            key = chunk.get("section_idx")
            if not groups or groups[-1][0].get("section_idx") != key:
                groups.append([chunk])
            else:
                groups[-1].append(chunk)
        raw = _merge_groups(groups)
    else:
        # 每块一组再合并 = 按块序累计，切点自然落在块边界
        raw = _merge_groups([[chunk] for chunk in chunks])

    return BatchPlan(
        batches=[
            (number, batch) for number, batch in enumerate(raw[:MAX_BATCHES], start=1)
        ],
        truncated=len(raw) > MAX_BATCHES,
    )


def _point_key(point: str) -> str:
    """知识点的归一化名（去重键）：全角转半角、大小写折叠、去掉空白与标点符号。

    「LL(1) 判定条件」「ll1 判定条件」「LL（1）判定条件」是同一个概念，靠它归一。
    只用来判重，不展示——原始写法留在 `point` 列，详情页显示的就是老师看惯的那个。
    """
    normalized = unicodedata.normalize("NFKC", point or "").casefold()
    kept = [
        char
        for char in normalized
        if not char.isspace() and not unicodedata.category(char).startswith(("P", "S"))
    ]
    return "".join(kept)[:200]


def _locate(payload: dict, chunks: list[dict]) -> list[dict]:
    """把模型回的知识点定位到具体块，收成可落库的行（**不做上限**）。

    定位只用 **fragment 编号**：模型只见过片段正文，从没见过文件 UUID，让它回显
    `file_id` 只能靠编（真实链路上就是这么把 5 个知识点全丢光的）。小整数它答得住。

    `chapter` 优先取该块的 `heading_path`（S1/S3 已落库），拿不到才用模型给的——
    模型给的章节名在 56 个二级标题的课件上常常只是同一个词，而完整路径能看出属于哪一章。

    行里带一个 `fragment`：它是 `_spread_across_fragments` 的唯一分组依据，落库时
    不读它（`_store` 只取自己认识的那几列）。`chunk_id` / `chunk_index` 是 P1 加上的：
    证据行要挂到块上，而「这个点的主证据」定义成该文件内 `MIN(chunk_index)` 的那一块。
    """
    by_fragment = {number: chunk for number, chunk in enumerate(chunks, start=1)}
    rows: list[dict] = []
    for raw in payload.get("knowledge_points") or []:
        if not isinstance(raw, dict):
            continue
        point = str(raw.get("point") or "").strip()
        if not point:
            continue
        try:
            fragment = int(raw.get("fragment"))
        except (TypeError, ValueError):
            continue
        chunk = by_fragment.get(fragment)
        if chunk is None:
            # 编出来的编号（「只能取 1 到 N」这条约束模型也会违反）：丢掉，不猜
            continue
        heading = (chunk.get("heading_path") or "").strip()
        chapter = heading or str(raw.get("chapter") or "").strip() or "未标注"
        rows.append(
            {
                "fragment": fragment,
                "file_id": str(chunk["file_id"]),
                "chunk_id": chunk["id"],
                "chunk_index": int(chunk.get("chunk_index") or 0),
                # 页码以片段自己的页为准：模型写错页码不该把知识点挂错页。
                # DOCX 没有页，这里就是 NULL
                "page": chunk.get("page_number"),
                "chapter": chapter[:200],
                "point": point[:200],
                "point_key": _point_key(point),
                "section_idx": chunk.get("section_idx"),
            }
        )
    return rows


def _spread_across_fragments(rows: list[dict], limit: int) -> list[dict]:
    """在片段之间**轮流**取到 `limit` 条：先每个片段一条，再回头给第二条。

    为什么不是「按顺序取前 limit 条」：一批 6 个片段、模型每片段回 2 个点，前 6 条
    全部来自前 3 个片段。真实语料上量出来的后果是——6 块的 PDF 只覆盖第 1..3 页
    （全文 1..6 页），即「只有前几页」，正是施工单 §6-2 要修的那个毛病。

    上限本身不变（调用方给的 `limit`），变的只是**留下哪几条**：同样是 6 条，铺在
    6 个片段上比挤在前 3 个片段上更接近「覆盖全文」。片段顺序 = 文档序，所以这条
    规则也是确定的、可复现的。
    """
    by_fragment: dict[int, list[dict]] = {}
    for row in rows:
        by_fragment.setdefault(row["fragment"], []).append(row)

    picked: list[dict] = []
    round_no = 0
    while len(picked) < limit:
        added = False
        for group in by_fragment.values():
            if len(picked) >= limit:
                break
            if round_no < len(group):
                picked.append(group[round_no])
                added = True
        if not added:
            break
        round_no += 1
    return picked


def _normalize_file_points(
    payload: dict,
    chunks: list[dict],
    *,
    limit: int | None = None,
) -> list[dict]:
    """模型一批的输出 → 可落库的行，上限按**批**算（`limit`）。

    与 `_normalize_points` 的差别只有一条，但那条是致命的：那个函数的
    `per_where` 上限是 `POINTS_PER_EXCERPT = 2`，键是 `_unit_key`（节 / 页）。
    文件级的一批跨多页甚至没有页码，套用它会把一整批压到 2 个点——57 页的课件
    （3 批）因此只出 6 个点，比改造前还少。

    同批去重的键是 `(section_idx, point_key)`，**不是** `point_key`：同一节里说两遍
    「死锁」是重复，而「React」在 3 节、「ReAct」在 5 节是两个概念。按 point_key
    去重会把后者静默吃掉（同形不同义），这是这套数据里最难发现的一种丢失。

    超上限时由 `_spread_across_fragments` 决定留哪几条，不是简单地砍掉尾巴。

    `limit` 省略时按**模型答到的片段数**算：
    `min(POINTS_PER_BATCH_MAX, 每片段 × len({row["fragment"]}))`。

    分子不是「本批块数」——那样会允许「只答了 3 个片段却留 20 个点」，与 prompt 的
    「每片段最多 2 个」冲突。详见 `POINTS_PER_BATCH_MAX` 上方的来历与代价。
    """
    located = _locate(payload, chunks)
    kept: list[dict] = []
    seen: set[tuple[object, str]] = set()
    for row in located:
        key = (row["section_idx"], row["point_key"])
        if key in seen:
            continue
        seen.add(key)
        kept.append(row)
    if limit is None:
        fragments = len({row["fragment"] for row in located})
        limit = min(POINTS_PER_BATCH_MAX, POINTS_PER_FRAGMENT * fragments)
    return _spread_across_fragments(kept, limit)


def _merge_across_batches(rows: list[dict]) -> list[dict]:
    """跨批只按 `(section_idx, point_key)` 收敛，**不在这一层做跨节合并**。

    曾经这里「同一概念只留第一次出现」——那是错的：`point_key` 是归一化名，
    「React（前端框架）」与「ReAct（agent 范式）」会归一成同一个键，后一条静默消失
    且没有任何痕迹。改成各留一条之后，同一个概念在两节都讲会存两条（清单里看起来
    重复），这比丢知识点轻。

    仍然收敛的是**同一节里重复出现**的那一份：一个批可能并了好几个小节，模型在相邻
    两小节里对同一个概念各回一次时，那一对确实是重复。

    P1 的合并发生在**上一层**（`_store`：归一化同名 → 一个点，别名留痕），不是这里。
    这一层保持「一行一个出处」：合并掉的行带着不同的 `chunk_id`，正好是那个点的
    多条证据；在这里就合并会把证据丢掉一条。
    """
    kept: list[dict] = []
    seen: set[tuple[object, str]] = set()
    for row in rows:
        key = (row["section_idx"], row["point_key"])
        if key in seen:
            continue
        seen.add(key)
        kept.append(row)
    return kept


@dataclass
class PointGroup:
    """一次提炼里**同一个归一化键**的全部出现。

    - `names`：出现过的写法，第一次出现的排第一（它就是主名）。同一个概念在两节被
      写成「React」和「ReAct」时这里是两个名字，落库时第二个进 `aliases`。
    - `chunk_ids`：全部证据块（按首次出现去重）——一个概念在两节都讲时两条都留。
    - `first_index`：最早出现的块号，用来把点排成文档序。
    """

    point_key: str
    names: list[str] = field(default_factory=list)
    chunk_ids: list[uuid.UUID] = field(default_factory=list)
    first_index: int = 0


def _group_by_point(rows: list[dict]) -> list[PointGroup]:
    """把「一行一个出处」按 `point_key` 收成组，按文档序返回。

    `notebook_knowledge_points` 的唯一键是 `(notebook_id, point_key)`，所以同一个键
    在一次提炼里可能出现多次：概念在两节都讲（`_merge_across_batches` 刻意不合并
    跨节同名），或者模型在两次调用里把同一个概念写成两种拼法。收成组是落库那一步的
    前提——不收的话 `ON CONFLICT ... DO UPDATE` 会报「同一行被影响两次」，后一条还会
    把前一条的证据挤掉。

    **两种拼法都要留下**（施工单 §7.1）：只留主名会让 `aliases` 永远为空，
    而「合并了哪些写法」正是这套数据里唯一能事后追查的痕迹。
    """
    groups: dict[str, PointGroup] = {}
    for row in rows:
        key = row["point_key"]
        group = groups.get(key)
        if group is None:
            group = PointGroup(point_key=key, first_index=row["chunk_index"])
            groups[key] = group
        if row["point"] not in group.names:
            group.names.append(row["point"])
        if row["chunk_id"] not in group.chunk_ids:
            group.chunk_ids.append(row["chunk_id"])
        group.first_index = min(group.first_index, row["chunk_index"])
    return sorted(groups.values(), key=lambda group: (group.first_index, group.point_key))


# ----------------------------------------------------------------------
# SQL：写入那一段（单事务，见模块 docstring 的「幂等」）
# ----------------------------------------------------------------------

# 换证据：只删「本笔记本 + 本文件」自己的证据行。
#
# **不能**写成 `WHERE chunk_id IN (SELECT id FROM chunks WHERE file_id = :f)`：
# 一份文件可以被两本笔记本引用、chunks 是共用的，按 chunk_id 无差别删会把另一个
# 笔记本的点挖空，随后那次 GC 把它们全删掉。加 `point_id` 的归属条件才只动自己。
DELETE_EVIDENCE_SQL = """
    DELETE FROM knowledge_point_evidence e
     USING notebook_knowledge_points p
     WHERE e.point_id = p.id
       AND p.notebook_id = :notebook_id
       AND e.chunk_id IN (SELECT id FROM chunks WHERE file_id = :file_id)
"""

# 写点：INSERT 侧 `aliases` 传 `'[]'`（**不能传 NULL**：`jsonb || NULL` 返回 NULL，
# 合并的那一支会撞 NOT NULL）。
#
# 别名拼的是「本次进入的 name」，且只在它 ≠ 已有 `name` 时追加。`|| EXCLUDED.aliases`
# 那一版永远是空操作（INSERT 侧是 `[]`）；若改成把「本次 name」塞进 aliases 再并，
# 同一写法在两份课件各出现一次（最常见的合并场景）就会把主名记成假别名。
#
# 多一个 `aliases @> jsonb_build_array(EXCLUDED.name)` 的判断：同一对被合并的写法
# 在第二次提炼时会再进来一遍，没有它 aliases 会每次重提都长一格（S4 重切、失败重试
# 都会重提）。它只是「不重复追加」，不改变主名与别名的语义。
UPSERT_POINT_SQL = """
    INSERT INTO notebook_knowledge_points AS nkp
        (id, notebook_id, point_key, name, aliases, created_at)
    VALUES
        (:id, :notebook_id, :point_key, :name, '[]'::jsonb, :created_at)
    ON CONFLICT (notebook_id, point_key) DO UPDATE SET
        aliases = CASE
            WHEN nkp.name = EXCLUDED.name THEN nkp.aliases
            WHEN nkp.aliases @> jsonb_build_array(EXCLUDED.name) THEN nkp.aliases
            ELSE nkp.aliases || jsonb_build_array(EXCLUDED.name)
        END
    RETURNING id, name
"""

INSERT_EVIDENCE_SQL = """
    INSERT INTO knowledge_point_evidence (id, point_id, chunk_id, created_at)
    VALUES (:id, :point_id, :chunk_id, :created_at)
    ON CONFLICT (point_id, chunk_id) DO NOTHING
"""

# 共享点的 GC：删掉本笔记本里**一条证据都没有**的点。
#
# 必须和写证据在同一个事务、同一把 advisory lock 之内：另一个文件的提炼若正处在
# 「点已插入、证据还没写」的中间态，这条 DELETE 会把它刚建的点删掉（READ COMMITTED
# 看不到未提交的行）。锁把这一段串起来之后，这条 SQL 只可能看到完整的结果。
GC_POINTS_SQL = """
    DELETE FROM notebook_knowledge_points p
     WHERE p.notebook_id = :notebook_id
       AND NOT EXISTS (
           SELECT 1 FROM knowledge_point_evidence e WHERE e.point_id = p.id
       )
"""


# ----------------------------------------------------------------------
# 服务
# ----------------------------------------------------------------------


class FilePointsService:
    """笔记本级知识点的读写入口（`ensure_file_points` 是唯一会触发提炼的那一个）。"""

    def __init__(self, session_factory=get_session) -> None:
        self._session = session_factory

    # -- 对外 ---------------------------------------------------------

    async def ensure_file_points(
        self, file_id: str, notebook_id: str, *, deadline_at: float
    ) -> tuple[str, list[str]]:
        """拿到这份文件在**这本笔记本里**贡献的知识点：`(status, point_ids)`。

        `deadline_at` 是**绝对时刻**（`time.monotonic()` 口径），从出题链路一路传下来。

        为什么是两段而不是 `list | None`：旧版用 `None` 表示拿不到、`[]` 表示
        「提炼成功但没有点」，两个返回值长得太像——调用方只要有一处把 `[]` 当失败，
        就会为一份已经判过 `empty` 的文件白烧一次模型调用。现在「能不能用」只有一个
        读法：`status == "ok"`。

        分派规则（施工单 §3.4：**指纹优先于终态**）：

        ==========================  ==========================================
        已有的东西                   做什么
        ==========================  ==========================================
        状态行 + 指纹一致 + `ok`      直接读，0 次模型调用
        状态行 + 指纹一致 + `empty`   直接返回（终态，不重试）
        状态行 + 指纹一致 + `failed`  `retry_count < 2` 重试，否则转 `gave_up`
        状态行 + 指纹一致 + `gave_up` / `no_text_layer`   直接返回
        状态行 + **指纹不一致**       一律重提，不看 `status`
        （无状态行，或指纹是 NULL）    重提
        ==========================  ==========================================

        **指纹必须在终态之前判**：否则 S4 删块那一次会把状态写成 `no_text_layer`
        （0 块被读成「没有文字层」），之后补回块也**永久不再提炼**——指纹变了就是
        「文件变了」，任何终态都该作废。NULL 也走这一支：026 之前的行没有指纹，
        宁可重提一次也不要把一份已经变过的文件当成终态。

        `empty` 不重试的理由：同样的输入、同样的温度，模型第二次回空数组的概率极高，
        重试只是白花钱。它和 `gave_up` 在读侧是同一个结论（拿不到），区别只在
        「为什么」——所以详情页要显示哪一句还得看 `status`。
        """
        fid = _uuid_or_none(file_id)
        nid = _uuid_or_none(notebook_id)
        if fid is None or nid is None:
            return (STATUS_MISSING, [])

        state = await self._load_state(fid, nid)
        fingerprint = await self._fingerprint(fid)
        # 同一份文件的指纹与状态行分成两次查库：中间那一刻若恰好重切，我们会拿一对
        # 不匹配的值 → 判「文件变了」→ 重提一次。方向是安全的（多重提而不是漏提）。
        same_version = (
            state is not None and state.get("chunks_fingerprint") == fingerprint
        )

        if state is not None and same_version:
            status = state["status"]
            if status == STATUS_OK:
                point_ids = await self._load_point_ids(nid, fid)
                if point_ids:
                    return (STATUS_OK, point_ids)
                # `ok` 却说没有行：异常残留（历史 bug / 手工删数据）。按 `empty` 处理，
                # 不能因为状态写着 ok 就返回空清单冒充成功；顺手把状态改正，否则这行
                # 以后每次都走一遍「ok 但没行」的分支
                logger.warning(
                    "file_points_ok_without_rows",
                    file_id=str(fid),
                    notebook_id=str(nid),
                )
                await self._write_state(
                    fid,
                    nid,
                    status=STATUS_EMPTY,
                    batch_total=int(state["batch_total"] or 0),
                    batch_done=int(state["batch_done"] or 0),
                    truncated=bool(state["truncated"]),
                    fingerprint=fingerprint,
                    error="状态为 ok 但没有任何知识点行（残留）",
                )
                return (STATUS_EMPTY, [])
            if status in (STATUS_NO_TEXT, STATUS_GAVE_UP, STATUS_EMPTY):
                return (status, [])

            if int(state["retry_count"] or 0) >= MAX_RETRIES:
                # 状态还停在 failed 而次数已用尽：补齐终态，下次不再进这里
                await self._mark_gave_up(
                    fid,
                    nid,
                    error=state.get("error_message") or "连续失败次数已到上限",
                    fingerprint=fingerprint,
                )
                return (STATUS_GAVE_UP, [])
        elif state is not None:
            logger.info(
                "file_points_stale_fingerprint",
                file_id=str(fid),
                notebook_id=str(nid),
                recorded=state.get("chunks_fingerprint"),
                current=fingerprint,
                status=state["status"],
            )

        return await self._extract(fid, nid, deadline_at=deadline_at)

    async def contributions(
        self, *, notebook_id: str, file_id: str
    ) -> list[dict]:
        """这份文件在**这本笔记本里**贡献了哪些点（施工单 §4 的唯一数据源）。

        每条带「主证据」推导出来的那几列：`chapter` 取该文件内 `MIN(chunk_index)`
        那一块的 `heading_path`（无结构 PDF 是 NULL，兜底 `未标注` ——
        `quiz_set_knowledge_points.chapter` 是 NOT NULL，不兜底会在写套卡时 500）。

        `shared` = 这个点在本笔记本的**别的文件**里也有证据。它只回答「答这题需要
        另一份资料吗」，不改变这一行属于谁：本文件贡献的那一行照旧只有本文件的主证据。

        只读，不触发提炼：出题链路先 `ensure_file_points`，成功了再来这里取详情；
        详情页（`read_points`）也走它，用户点开资料时不该开始几十秒的提炼。

        Returns:
            `[{point_id, file_id, point, point_key, chapter, page, section_idx,
            chunk_id, shared}, ...]`，按文档序（主证据的 `chunk_index`）。
        """
        fid = _uuid_or_none(file_id)
        nid = _uuid_or_none(notebook_id)
        if fid is None or nid is None:
            return []

        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT DISTINCT ON (p.id)
                               p.id            AS point_id,
                               p.name          AS point,
                               p.point_key     AS point_key,
                               c.id            AS chunk_id,
                               c.chunk_index   AS chunk_index,
                               c.heading_path  AS heading_path,
                               c.page_number   AS page_number,
                               c.section_idx   AS section_idx,
                               EXISTS (
                                   SELECT 1
                                     FROM knowledge_point_evidence other_e
                                     JOIN chunks other_c ON other_c.id = other_e.chunk_id
                                    WHERE other_e.point_id = p.id
                                      AND other_c.file_id <> :file_id
                               )               AS shared
                          FROM notebook_knowledge_points p
                          JOIN knowledge_point_evidence e ON e.point_id = p.id
                          JOIN chunks c ON c.id = e.chunk_id
                         WHERE p.notebook_id = :notebook_id
                           AND c.file_id = :file_id
                         ORDER BY p.id, c.chunk_index, c.id
                        """
                    ),
                    {"notebook_id": nid, "file_id": fid},
                )
            ).mappings().all()

        rows = sorted(rows, key=lambda row: (row["chunk_index"], row["point"]))
        return [
            {
                "point_id": str(row["point_id"]),
                # `file_id` 一并给出：调用方（`_seed_file_points`）要按
                # 「(点, 文件) 一行」把它写进套卡表，双写的老列里的 file_id 就是它
                "file_id": str(fid),
                "point": row["point"],
                "point_key": row["point_key"],
                "chapter": (row["heading_path"] or "").strip() or "未标注",
                "page": row["page_number"],
                "section_idx": row["section_idx"],
                "chunk_id": str(row["chunk_id"]),
                "shared": bool(row["shared"]),
            }
            for row in rows
        ]

    async def read_points(self, file_id: str, notebook_id: str) -> dict:
        """只读一份文件的清单与状态（详情页折叠区用，绝不触发提炼）。

        Returns:
            `{"status", "truncated", "points", "batch_total", "batch_done"}`。
            没有任何记录时 `status` 是 `missing`——不是 `ok`，也不能装作 0 个点。
            每条 point 是 `{point_id, point, chapter, page, shared, reference_questions}`：
            `shared` 表示这个概念在本笔记本的**别的文件**里也有证据（施工单 §4）；
            `reference_questions` 是「这个点以前考过什么」（S5，只读参考，不参与出题）。
        """
        empty = {
            "status": STATUS_MISSING,
            "truncated": False,
            "points": [],
            "batch_total": 0,
            "batch_done": 0,
        }
        fid = _uuid_or_none(file_id)
        nid = _uuid_or_none(notebook_id)
        if fid is None or nid is None:
            return empty

        state = await self._load_state(fid, nid)
        if state is None:
            return empty

        points: list[dict] = []
        status = state["status"]
        if status == STATUS_OK:
            points = await self.contributions(notebook_id=str(nid), file_id=str(fid))
            if not points:
                # 与 ensure_file_points 同一口径：ok 但 0 行不是成功
                status = STATUS_EMPTY
                logger.warning(
                    "file_points_ok_without_rows",
                    file_id=str(fid),
                    notebook_id=str(nid),
                )

        # 参考题：一条批量 SQL（不是逐点查）。只读，试卷切成题 + 标过之后才有值
        async with self._session() as session:
            references = await reference_questions(
                session,
                notebook_id=str(nid),
                point_ids=[row["point_id"] for row in points],
            )

        return {
            "status": status,
            "truncated": bool(state["truncated"]),
            "points": [
                {
                    "point_id": row["point_id"],
                    "point": row["point"],
                    "chapter": row["chapter"],
                    "page": row["page"],
                    "shared": row["shared"],
                    "reference_questions": references.get(row["point_id"], []),
                }
                for row in points
            ],
            "batch_total": int(state["batch_total"] or 0),
            "batch_done": int(state["batch_done"] or 0),
        }

    # -- 提炼 ---------------------------------------------------------

    async def _extract(
        self, file_id: uuid.UUID, notebook_id: uuid.UUID, *, deadline_at: float
    ) -> tuple[str, list[str]]:
        """按批提炼一份文件并落库；返回 `(status, point_ids)`。

        **提炼在事务外**：整段的模型调用（可能几十秒）不持有任何数据库事务，
        只在最后落库时开一个短事务（`_store`）。这是 R1 拆掉的坑：一个事务从入口
        包到 commit、中间夹着多次模型调用，池 20 + 溢出 10，点 20 张卡就能把库抽干。
        """
        chunks = await self._load_chunks(file_id)
        fingerprint = await self._fingerprint(file_id)
        if not chunks:
            # 扫描件（432 页图像型的那种）：没有可用文字块，先走这一步就不再花模型调用。
            #
            # **指纹照写**，理由见施工单 §3.4：`no_text_layer` 是终态，但它是
            # 「这一版分块没有文字」的终态，不是「这份文件永远没有文字」。指纹一存，
            # S4 补回块之后那一次读写就算得出「文件变了」，终态自然作废。
            await self._write_state(
                file_id,
                notebook_id,
                status=STATUS_NO_TEXT,
                batch_total=0,
                batch_done=0,
                truncated=False,
                fingerprint=fingerprint,
            )
            logger.info(
                "file_points_no_text_layer",
                file_id=str(file_id),
                notebook_id=str(notebook_id),
                fingerprint=fingerprint,
            )
            return (STATUS_NO_TEXT, [])

        plan = _plan_batches(chunks)
        # 在途状态：`failed` + batch_total，卡片据此显示「正在整理（1/3）」。
        # 崩在这里也不会留下假的 ok（进程被杀 → 下次出题按 failed 重试）
        await self._write_state(
            file_id,
            notebook_id,
            status=STATUS_FAILED,
            batch_total=plan.total,
            batch_done=0,
            truncated=plan.truncated,
            fingerprint=fingerprint,
            error=None,
        )

        collected: list[dict] = []
        done = 0
        # 只把「调模型」这一段放进全局信号量：读库与写库没有并发压力，占着名额只会
        # 让 5 个文件排队等三个空位却什么都没在跑
        async with _extraction_semaphore():
            for batch_no, batch_chunks in plan.batches:
                batch_deadline = min(deadline_at, time.monotonic() + BATCH_BUDGET_S)
                try:
                    collected.extend(
                        await self._extract_batch(
                            file_id,
                            batch_no,
                            batch_chunks,
                            deadline_at=batch_deadline,
                        )
                    )
                except (DeadlineExceeded, UpstreamError, ValidationError) as exc:
                    # 三个都接住：预算到点、网关 429/5xx 用尽重试、模型回了不成形的
                    # JSON。少接一个，一次限流就变成 500 而不是「这份文件下次再试」
                    logger.error(
                        "file_points_extract_failed",
                        file_id=str(file_id),
                        batch=batch_no,
                        error=str(exc),
                    )
                    status = await self._record_failure(
                        file_id,
                        notebook_id,
                        error=str(exc),
                        batch_total=plan.total,
                        batch_done=done,
                        truncated=plan.truncated,
                        fingerprint=fingerprint,
                    )
                    if status == STATUS_GAVE_UP:
                        logger.warning(
                            "file_points_gave_up", file_id=str(file_id), batch=batch_no
                        )
                    return (status, [])

                done += 1
                if done < plan.total:
                    await self._write_state(
                        file_id,
                        notebook_id,
                        status=STATUS_FAILED,
                        batch_total=plan.total,
                        batch_done=done,
                        truncated=plan.truncated,
                        fingerprint=fingerprint,
                        error=None,
                    )

        merged = _merge_across_batches(collected)
        kept = merged[:POINTS_PER_FILE]
        if len(merged) > POINTS_PER_FILE:
            logger.info(
                "file_points_truncated_by_cap",
                file_id=str(file_id),
                kept=POINTS_PER_FILE,
                dropped=len(merged) - POINTS_PER_FILE,
            )

        if not kept:
            # 有文字层、模型也好好回了，就是一个点都没提炼出来：这是 `empty`，
            # **不是 `ok`**。写 ok 会让「0 个点的成功」在下一次出题时被当成缓存命中
            logger.warning("file_points_empty", file_id=str(file_id), batches=done)
            # 递增 `retry_count` 会把它算进「连续失败」，而空清单不是失败、也不重试：
            # 同样输入同样温度，第二次大概率还是空数组，重试只是白花钱
            await self._record_empty(
                file_id,
                notebook_id,
                batch_total=plan.total,
                batch_done=done,
                truncated=plan.truncated,
                fingerprint=fingerprint,
            )
            return (STATUS_EMPTY, [])

        point_ids = await self._store(
            file_id,
            notebook_id,
            kept,
            plan=plan,
            done=done,
            fingerprint=fingerprint,
        )
        logger.info(
            "file_points_extracted",
            file_id=str(file_id),
            notebook_id=str(notebook_id),
            batches=plan.total,
            points=len(point_ids),
            truncated=plan.truncated,
        )
        return (STATUS_OK, point_ids)

    async def _extract_batch(
        self,
        file_id: uuid.UUID,
        batch_no: int,
        chunks: list[dict],
        *,
        deadline_at: float,
    ) -> list[dict]:
        """提炼一批。prompt 与 JSON 解析复用按套卡那条路径的实现。

        为什么复用而不是另写一份 prompt：同一种「从片段里抄概念」的活，两份模板
        只会让人改一处忘一处（`_render_extraction_prompt` 已经有 material / section /
        exam 三套，全在同一个模块里）。

        `mode`：这批块有 `heading_path` 就用 `section`（prompt 抬头带节路径，模型
        不用猜章节），否则用 `material`（抬头带页码）。两条都只是文案差别，流程一样。
        """
        # 函数内 import：本模块与 `quiz_generation_service` 是双向引用（它要用这里的
        # `ensure_file_points` 接出题链路）。模块级互相 import 就成了环，而环在
        # 「谁先被 import」不同时会炸在进程启动阶段——那种 bug 只在换一个 import
        # 顺序时才出现，最难查。函数内的一句在调用时才解析，两边必然都已加载完。
        from services.quiz_generation_service import (
            _EXTRACTION_TEMPERATURE,
            _render_extraction_prompt,
            quiz_generation_service as asker,
        )

        mode = (
            "section"
            if any((chunk.get("heading_path") or "").strip() for chunk in chunks)
            else "material"
        )
        prompt = _render_extraction_prompt(chunks, mode=mode)
        payload = await asker._ask_json(
            prompt,
            stage=EXTRACT_STAGE,
            session_id=f"{_SESSION_PREFIX}{file_id}",
            temperature=_EXTRACTION_TEMPERATURE,
            deadline_at=deadline_at,
        )
        if not isinstance(payload, dict):
            # 模型偶尔回一个数组（只看 {"knowledge_points": [...]} 的内部那层）
            payload = {"knowledge_points": payload}
        points = _normalize_file_points(payload, chunks)
        raw = payload.get("knowledge_points")
        # 事件名与 `_ask_json` 的 `quiz_llm_call` 分开：那条记的是「一次调用」，
        # 这条记的是「一批收成了几个点」，同名会让日志里出现两条含义不同的同一事件
        logger.info(
            "file_points_batch_extracted",
            file_id=str(file_id),
            batch=batch_no,
            chunks=len(chunks),
            returned=len(raw) if isinstance(raw, list) else None,
            points=len(points),
        )
        return points

    # -- 读写 ---------------------------------------------------------

    async def _load_chunks(self, file_id: uuid.UUID) -> list[dict]:
        """这份文件的可提炼块，按文档序。

        「有没有文字层」这一个判断只写在**一处**（下面的 `content.strip()`）：
        PG 的 `btrim(x)` 默认只去掉空格，`"\\n\\t"` 这种正文它算「有内容」，
        而 Python 的 `strip()` 才算得出「整块都是空白」。两边各判一次就会不一致，
        不一致的表现是：扫描件被判成「有文字」，白烧一次模型调用。

        P1 起「同一件事还有第二个读者」——`_chunk_fingerprint` 里那条
        `regexp_replace(content, '^\\s+|\\s+$', '', 'g') <> ''`。两条判据必须等价
        （PG 的 `\\s` 与 Python `strip()` 的空白集合一致），所以那一条也写在注释里
        交叉指过来：谁要改其中一条，另一条必须跟着改。
        """
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT c.id, c.file_id, c.chunk_index, c.content,
                               c.page_number, c.section_idx, c.heading_path,
                               f.original_filename AS doc_title
                        FROM chunks c
                        JOIN files f ON f.id = c.file_id
                        WHERE c.file_id = :file_id
                          AND c.content IS NOT NULL
                        ORDER BY c.chunk_index, c.id
                        """
                    ),
                    {"file_id": file_id},
                )
            ).mappings().all()
        return [dict(row) for row in rows if (row["content"] or "").strip()]

    async def _fingerprint(self, file_id: uuid.UUID) -> str:
        """当前分块指纹（口径在模块级的 `_chunk_fingerprint`，这里只借一个会话）。

        刻意不做方法级实现：写侧、读侧、迁移脚本必须拿到**同一个串**，
        多一份实现就多一个「每读必重提」的机会。
        """
        async with self._session() as session:
            return await _chunk_fingerprint(session, file_id)

    async def _load_state(
        self, file_id: uuid.UUID, notebook_id: uuid.UUID
    ) -> dict | None:
        """这份资料在**这本笔记本里**的状态行（主键是 `(notebook_id, file_id)`）。

        `chunks_fingerprint` 一起读出来：读侧要拿它和当前块比对，而「读状态」与
        「读指纹」分成两次查库会让中间那一刻的重切插进来，得到一对不匹配的值。
        """
        async with self._session() as session:
            row = (
                await session.execute(
                    text(
                        """
                        SELECT status, extracted_at, batch_total, batch_done,
                               truncated, retry_count, chunks_fingerprint,
                               error_message
                        FROM notebook_knowledge_extractions
                        WHERE notebook_id = :notebook_id AND file_id = :file_id
                        """
                    ),
                    {"notebook_id": notebook_id, "file_id": file_id},
                )
            ).mappings().first()
        return dict(row) if row is not None else None

    async def _load_point_ids(
        self, notebook_id: uuid.UUID, file_id: uuid.UUID
    ) -> list[str]:
        """这份文件在本书笔记本里贡献了哪些点（按该文件内主证据的文档序）。

        「贡献」= 有至少一条证据落在这份文件的块上。所以同一本笔记本里由另一份课件
        贡献的同名点不会出现在这里——这正是「文件只是证据来源」的意思。
        """
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT p.id::text       AS point_id,
                               MIN(c.chunk_index) AS first_index
                          FROM notebook_knowledge_points p
                          JOIN knowledge_point_evidence e ON e.point_id = p.id
                          JOIN chunks c ON c.id = e.chunk_id
                         WHERE p.notebook_id = :notebook_id
                           AND c.file_id = :file_id
                         GROUP BY p.id, p.name
                         ORDER BY first_index, p.name
                        """
                    ),
                    {"notebook_id": notebook_id, "file_id": file_id},
                )
            ).all()
        return [str(row[0]) for row in rows]

    async def _store(
        self,
        file_id: uuid.UUID,
        notebook_id: uuid.UUID,
        rows: list[dict],
        *,
        plan: BatchPlan,
        done: int,
        fingerprint: str,
    ) -> list[str]:
        """单事务：换证据 → UPSERT 点 → 写证据 → GC 孤儿点 → 更新状态。

        五步必须在**同一个事务**里，而且事务开头就按笔记本抢 advisory lock
        （`pg_advisory_xact_lock(hashtext(notebook_id))`）：

        - 分开提交会出现「证据没了、点还在」的中间态，读侧那一瞬间看到的是空清单
        - GC 在 READ COMMITTED 下看不到别的未提交事务写的证据。同一笔记本的两份课件
          同时提炼时（一份共享点），GC 会把另一个事务刚建的点当成「没有证据」删掉。
          锁只覆盖写库这几毫秒，模型调用早在事务外跑完了
        - `hashtext` 的碰撞只是让两本笔记本多排一次队，不影响正确性

        为什么要先 DELETE 证据：只靠 `ON CONFLICT DO NOTHING` 的话，第二次提炼出的
        一组不同的点会**并集**到第一次上，条目只增不减。「重跑两次结果一致」这条
        性质就是 DELETE 挣来的（`ON CONFLICT` 只作并发兜底）。

        Returns:
            本文档贡献的 point_id 列表（按主证据的文档序）。
        """
        now = datetime.now(timezone.utc)
        groups = _group_by_point(rows)

        async with self._session() as session:
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                {"key": str(notebook_id)},
            )
            await session.execute(
                text(DELETE_EVIDENCE_SQL),
                {"notebook_id": notebook_id, "file_id": file_id},
            )

            point_ids: dict[str, uuid.UUID] = {}
            for group in groups:
                # 一个键的**每种写法各跑一次** UPSERT：第一次是 INSERT（主名），
                # 之后每次撞同一行、`EXCLUDED.name` 是不同的写法 → 进 aliases。
                # 只跑主名的话，同一次提炼里的第二种拼法会静默消失，aliases 永远是空。
                for name in group.names:
                    existing = (
                        await session.execute(
                            text(UPSERT_POINT_SQL),
                            {
                                "id": uuid.uuid4(),
                                "notebook_id": notebook_id,
                                "point_key": group.point_key,
                                "name": name,
                                "created_at": now,
                            },
                        )
                    ).mappings().first()
                    point_ids[group.point_key] = existing["id"]
                    if existing["name"] != name:
                        # 施工单 §7.1 的「留痕」：合并被接受，但必须能在日志里查到
                        # 「哪个文件的哪种写法被并进了哪个主名」
                        logger.info(
                            "knowledge_point_merged",
                            notebook_id=str(notebook_id),
                            file_id=str(file_id),
                            point_key=group.point_key,
                            kept=existing["name"],
                            merged=name,
                        )

            for group in groups:
                for chunk_id in group.chunk_ids:
                    await session.execute(
                        text(INSERT_EVIDENCE_SQL),
                        {
                            "id": uuid.uuid4(),
                            "point_id": point_ids[group.point_key],
                            "chunk_id": chunk_id,
                            "created_at": now,
                        },
                    )

            await session.execute(
                text(GC_POINTS_SQL), {"notebook_id": notebook_id}
            )

            await session.execute(
                text(
                    """
                    INSERT INTO notebook_knowledge_extractions
                        (notebook_id, file_id, status, extracted_at, batch_total,
                         batch_done, truncated, retry_count, chunks_fingerprint,
                         error_message)
                    VALUES
                        (:notebook_id, :file_id, :status, :extracted_at, :batch_total,
                         :batch_done, :truncated, 0, :fingerprint, NULL)
                    ON CONFLICT (notebook_id, file_id) DO UPDATE SET
                        status = EXCLUDED.status,
                        extracted_at = EXCLUDED.extracted_at,
                        batch_total = EXCLUDED.batch_total,
                        batch_done = EXCLUDED.batch_done,
                        truncated = EXCLUDED.truncated,
                        retry_count = 0,
                        chunks_fingerprint = EXCLUDED.chunks_fingerprint,
                        error_message = NULL
                    """
                ),
                {
                    "notebook_id": notebook_id,
                    "file_id": file_id,
                    "status": STATUS_OK,
                    "extracted_at": now,
                    "batch_total": plan.total,
                    "batch_done": done,
                    "truncated": plan.truncated,
                    "fingerprint": fingerprint,
                },
            )
            await session.commit()

        return [str(point_ids[group.point_key]) for group in groups]

    async def _write_state(
        self,
        file_id: uuid.UUID,
        notebook_id: uuid.UUID,
        *,
        status: str,
        batch_total: int,
        batch_done: int,
        truncated: bool,
        fingerprint: str | None,
        error: str | None = None,
    ) -> None:
        """覆盖写法（不动 `retry_count`）：进度、终态、废弃态都走它。

        每次写都带上指纹。少了它，一行「状态已定但指纹是 NULL」会让读侧每次都判
        「文件变了」→ 每读必重提，而且不报错：表现只是「怎么又慢了一次」。
        """
        async with self._session() as session:
            await session.execute(
                text(
                    """
                    INSERT INTO notebook_knowledge_extractions
                        (notebook_id, file_id, status, extracted_at, batch_total,
                         batch_done, truncated, retry_count, chunks_fingerprint,
                         error_message)
                    VALUES
                        (:notebook_id, :file_id, :status, NULL, :batch_total,
                         :batch_done, :truncated, 0, :fingerprint, :error_message)
                    ON CONFLICT (notebook_id, file_id) DO UPDATE SET
                        status = EXCLUDED.status,
                        extracted_at = NULL,
                        batch_total = EXCLUDED.batch_total,
                        batch_done = EXCLUDED.batch_done,
                        truncated = EXCLUDED.truncated,
                        chunks_fingerprint = EXCLUDED.chunks_fingerprint,
                        error_message = EXCLUDED.error_message
                    """
                ),
                {
                    "notebook_id": notebook_id,
                    "file_id": file_id,
                    "status": status,
                    "batch_total": batch_total,
                    "batch_done": batch_done,
                    "truncated": truncated,
                    "fingerprint": fingerprint,
                    "error_message": error,
                },
            )
            await session.commit()

    async def _record_failure(
        self,
        file_id: uuid.UUID,
        notebook_id: uuid.UUID,
        *,
        error: str,
        batch_total: int,
        batch_done: int,
        truncated: bool,
        fingerprint: str | None,
    ) -> str:
        """一次失败：`retry_count += 1`，到 `MAX_RETRIES` 转 `gave_up`。

        **不把「不可重试」编码进 `error_message`**：那是自由文本，用它表达状态，下一
        次判断只能靠字符串匹配，文案一改就静默改变行为。状态由 `status` 说，
        次数由 `retry_count` 说。
        """
        return await self._bump_retry(
            file_id,
            notebook_id,
            status=STATUS_FAILED,
            error=error,
            batch_total=batch_total,
            batch_done=batch_done,
            truncated=truncated,
            fingerprint=fingerprint,
        )

    async def _record_empty(
        self,
        file_id: uuid.UUID,
        notebook_id: uuid.UUID,
        *,
        batch_total: int,
        batch_done: int,
        truncated: bool,
        fingerprint: str | None,
    ) -> None:
        """提炼成功但 0 个点：写 `empty`，**不写 ok、也不加 `retry_count`**。

        `retry_count` 记的是「连续失败次数」，空清单不是失败（模型好好回了，只是这段
        内容没有可提炼的概念）。把它算进失败次数，会让一份「两次都是空」的文件变成
        `gave_up`，而 `gave_up` 在界面上说的是「连续两次没整理成功」——那是在撒谎。

        `empty` 本身是终态：读侧在指纹一致时直接返回，不再自动重试。
        """
        await self._write_state(
            file_id,
            notebook_id,
            status=STATUS_EMPTY,
            batch_total=batch_total,
            batch_done=batch_done,
            truncated=truncated,
            fingerprint=fingerprint,
            error="模型没有提炼出任何知识点",
        )

    async def _bump_retry(
        self,
        file_id: uuid.UUID,
        notebook_id: uuid.UUID,
        *,
        status: str,
        error: str | None,
        batch_total: int,
        batch_done: int,
        truncated: bool,
        fingerprint: str | None,
    ) -> str:
        """失败与空清单共用的那一步：次数 +1，然后按次数决定要不要转 `gave_up`。

        两条语句在同一个事务里：`retry_count + 1` 与 `>= MAX_RETRIES` 的判断放在同一
        处（SQL），不会出现「算的时候是 1、写的时候是 2」这种两处各算一遍的漂移。
        """
        async with self._session() as session:
            await session.execute(
                text(
                    """
                    INSERT INTO notebook_knowledge_extractions
                        (notebook_id, file_id, status, extracted_at, batch_total,
                         batch_done, truncated, retry_count, chunks_fingerprint,
                         error_message)
                    VALUES
                        (:notebook_id, :file_id, :status, NULL, :batch_total,
                         :batch_done, :truncated, 1, :fingerprint, :error_message)
                    ON CONFLICT (notebook_id, file_id) DO UPDATE SET
                        status = EXCLUDED.status,
                        extracted_at = NULL,
                        batch_total = EXCLUDED.batch_total,
                        batch_done = EXCLUDED.batch_done,
                        truncated = EXCLUDED.truncated,
                        retry_count = notebook_knowledge_extractions.retry_count + 1,
                        chunks_fingerprint = EXCLUDED.chunks_fingerprint,
                        error_message = EXCLUDED.error_message
                    """
                ),
                {
                    "notebook_id": notebook_id,
                    "file_id": file_id,
                    "status": status,
                    "batch_total": batch_total,
                    "batch_done": batch_done,
                    "truncated": truncated,
                    "fingerprint": fingerprint,
                    "error_message": error,
                },
            )
            await session.execute(
                text(
                    """
                    UPDATE notebook_knowledge_extractions
                       SET status = :gave_up
                     WHERE notebook_id = :notebook_id
                       AND file_id = :file_id
                       AND retry_count >= :max_retries
                    """
                ),
                {
                    "gave_up": STATUS_GAVE_UP,
                    "notebook_id": notebook_id,
                    "file_id": file_id,
                    "max_retries": MAX_RETRIES,
                },
            )
            final = (
                await session.execute(
                    text(
                        "SELECT status FROM notebook_knowledge_extractions"
                        " WHERE notebook_id = :notebook_id AND file_id = :file_id"
                    ),
                    {"notebook_id": notebook_id, "file_id": file_id},
                )
            ).scalar()
            await session.commit()
        return str(final)

    async def _mark_gave_up(
        self,
        file_id: uuid.UUID,
        notebook_id: uuid.UUID,
        *,
        error: str,
        fingerprint: str | None,
    ) -> None:
        """把已经用尽次数的行补齐终态（幂等：重复调用写同一个值）。"""
        async with self._session() as session:
            await session.execute(
                text(
                    """
                    UPDATE notebook_knowledge_extractions
                       SET status = :gave_up,
                           extracted_at = NULL,
                           chunks_fingerprint = COALESCE(
                               chunks_fingerprint, :fingerprint
                           ),
                           error_message = COALESCE(error_message, :error)
                     WHERE notebook_id = :notebook_id AND file_id = :file_id
                    """
                ),
                {
                    "gave_up": STATUS_GAVE_UP,
                    "notebook_id": notebook_id,
                    "file_id": file_id,
                    "fingerprint": fingerprint,
                    "error": error,
                },
            )
            await session.commit()


def _uuid_or_none(value: object) -> uuid.UUID | None:
    """id 不是合法 UUID 时与「不存在」同义（不让 500 泄露内部格式）。"""
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


# ----------------------------------------------------------------------
# 分块指纹：写侧、读侧、迁移脚本**共用这一个函数**
# ----------------------------------------------------------------------

# 「这一块有文字」的判据。`btrim()` 只去空格，`"\n\t"` 这种整块空白的正文它算
# 「有内容」；`strip()` 才算得出「整块都是空白」。两侧各判一次就会不一致，不一致的
# 表现是「扫描件被判成有文字，白烧一次模型调用」。所以这里用 `regexp_replace` 的
# `\s` —— 与 Python `str.strip()` 的空白集合（空格 / \t / \n / \r / \f / \v）一致。
_HAS_TEXT_SQL = r"regexp_replace(c.content, '^\s+|\s+$', '', 'g') <> ''"

# 没有任何块 / 文件行不存在时的指纹。**恒定值**：0 块的文件，无论什么时候看都是
# 这个串，所以「0 块」这件事本身可以被指纹表达出来（见 `_extract` 的 0 块分支）。
FINGERPRINT_EMPTY = "0:0:-1"

CHUNK_FINGERPRINT_SQL = f"""
    SELECT coalesce(f.chunker_version, 0)                       AS version,
           count(c.id) FILTER (WHERE {_HAS_TEXT_SQL})           AS n,
           coalesce(
               max(c.chunk_index) FILTER (WHERE {_HAS_TEXT_SQL}),
               -1
           )                                                    AS max_idx
      FROM files f
      LEFT JOIN chunks c ON c.file_id = f.id
     WHERE f.id = :file_id
     GROUP BY f.chunker_version
"""


async def _chunk_fingerprint(session, file_id: object) -> str:
    """这份文件当前的分块指纹：`{chunker_version}:{非空白块数}:{最大块号}`。

    **写侧、读侧、迁移脚本都只许调它**，任何一侧自己写 SQL 都会造成「每读必重提」
    （两侧算出来的串差一个字符，读侧就永远认为文件变了），而且不报错、不告警。

    `chunker_version` 取 `files.chunker_version`：S4 重切会改这个号，于是「同块数、
    同最大块号但换了一套切法」也能被认出来。

    **已知局限（写进代码而不是只写进文档）**：不含内容哈希。内容变了但块数与最大块号
    恰好不变时判「一致」。当前这不成问题——文件按 sha256 去重、内容不可变，改内容
    等于换 `file_id`；唯一漏判是「S4 同版本号重切且块数恰好不变」，概率低且 S4 会
    重置状态行。真要收紧就换成 `md5(string_agg(content, '' ORDER BY chunk_index))`，
    代价是每读一次要扫全文。

    文件行不存在时返回 `FINGERPRINT_EMPTY`（与「0 块」同一个串）：调用方拿到的
    是一份可比较的事实，不是异常。
    """
    fid = _uuid_or_none(file_id)
    if fid is None:
        return FINGERPRINT_EMPTY
    row = (
        await session.execute(text(CHUNK_FINGERPRINT_SQL), {"file_id": fid})
    ).mappings().first()
    if row is None:
        return FINGERPRINT_EMPTY
    max_idx = row["max_idx"]
    return f"{int(row['version'] or 0)}:{int(row['n'] or 0)}:{int(max_idx if max_idx is not None else -1)}"


# 单例：与 `quiz_generation_service` / `file_service` 同一写法，调用方不用自己 new
file_points_service = FilePointsService()
