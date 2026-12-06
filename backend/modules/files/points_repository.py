"""笔记本级知识点的 SQL 唯一出处。

     notebook_knowledge_points         一个概念在一本笔记本里一行（UNIQUE (notebook_id, point_key)）
     knowledge_point_evidence          这个点在哪些块里出现过（一行一个 (点, 块)）
     notebook_knowledge_extractions    一份资料在一本笔记本里的提炼状态

原来这些语句全在 ``services/file_points_service.py`` 里；搬到这里之后，service 只做
分批、提炼编排、状态机判断、日志与错误映射。分批与归一化是纯函数，不碰库，留在那边。

事务边界仍由调用方掌握：每个方法第一个参数收 ``session``，仓库层不 open session、
不 commit。原因是 ``_store`` 那五步（换证据 → UPSERT 点 → 写证据 → GC 孤儿点 →
写状态）必须在**同一个事务**里，而且开头就按笔记本抢 advisory lock；仓库层替调用方
开事务就做不到这一点。

方言：类型强转走 ``storage.dialect``（``CAST(... AS ...)`` 与 ``::`` 是同一件事），
本模块不手写 ``::``；UUID 参数走 ``uuid_param`` / ``any_param``，SQLite 侧落 32 位
十六进制。PG 专有构造全部收进片段：事务级 advisory lock、JSON 数组的「判存在 /
追加」、首尾空白判据。语句形状上的两处（``DISTINCT ON`` 与 ``JOIN LATERAL``）改成了
窗口函数 / CTE，两种库同一份文本。
``FILTER (WHERE ...)`` 两种库都认，不动。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Sequence

from sqlalchemy import text

from storage import dialect
from storage.queries import ADVISORY_LOCK_SQL

# ----------------------------------------------------------------------
# 读
# ----------------------------------------------------------------------

# 这份文件在**这本笔记本里**贡献的点，每条带「主证据」那几列。
#
# `DISTINCT ON (p.id)` 只留主证据：`ORDER BY p.id, c.chunk_index, c.id` 让每个点取
# 块号最小的那一块（同块号按 id 决胜，保证每次是同一行）。
#
# `shared` 的子查询问的是「本笔记本的**别的文件**里还有没有这个点的证据」：它不改变
# 这一行属于谁，只回答「答这题需要另一份资料吗」。
CONTRIBUTIONS_SQL = """
    SELECT point_id, point, point_key, chunk_id, chunk_index,
           heading_path, page_number, section_idx, shared
      FROM (
        SELECT p.id            AS point_id,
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
               )               AS shared,
               ROW_NUMBER() OVER (
                   PARTITION BY p.id ORDER BY c.chunk_index, c.id
               )               AS rn
          FROM notebook_knowledge_points p
          JOIN knowledge_point_evidence e ON e.point_id = p.id
          JOIN chunks c ON c.id = e.chunk_id
         WHERE p.notebook_id = :notebook_id
           AND c.file_id = :file_id
      ) picked
     WHERE rn = 1
     ORDER BY point_id, chunk_index, chunk_id
"""

# 一份文件的内容块，按文档序。`content IS NOT NULL` 只排掉空列：
# 「整块都是空白」由调用方用 Python 的 `strip()` 判（与下面的 `_HAS_TEXT_SQL` 必须等价）。
CHUNKS_SQL = """
    SELECT c.id, c.file_id, c.chunk_index, c.content,
           c.page_number, c.section_idx, c.heading_path,
           f.original_filename AS doc_title
    FROM chunks c
    JOIN files f ON f.id = c.file_id
    WHERE c.file_id = :file_id
      AND c.content IS NOT NULL
    ORDER BY c.chunk_index, c.id
"""

STATE_SQL = """
    SELECT status, extracted_at, batch_total, batch_done,
           truncated, retry_count, chunks_fingerprint,
           error_message
    FROM notebook_knowledge_extractions
    WHERE notebook_id = :notebook_id AND file_id = :file_id
"""

# 这份文件在本书笔记本里贡献了哪些点，按该文件内主证据的文档序。
#
# 「贡献」= 有至少一条证据落在这份文件的块上。所以同一本笔记本里由另一份课件贡献的
# 同名点不会出现在这里——这正是「文件只是证据来源」的意思。
POINT_IDS_SQL = f"""
    SELECT {dialect.cast("p.id", "text")}       AS point_id,
           MIN(c.chunk_index) AS first_index
      FROM notebook_knowledge_points p
      JOIN knowledge_point_evidence e ON e.point_id = p.id
      JOIN chunks c ON c.id = e.chunk_id
     WHERE p.notebook_id = :notebook_id
       AND c.file_id = :file_id
     GROUP BY p.id, p.name
     ORDER BY first_index, p.name
"""

# 选点的候选行（施工单 §2.1）：一个点一行，带「薄弱 / 套龄 / 曝光 / 文件 / 节」四项状态。
# 选点本身（分数、乘性因子、迭代取前 2 随机 1）是业务策略，留在
# ``services/point_selection.py``——它是纯函数，也是那条策略的唯一依据。
#
# **两个 CTE 都必须穿过 `quiz_set_knowledge_points`**：`quizzes.knowledge_point_id` 指向
# 的是那张表的**行 id**（每套新建一批行），不是笔记本点 id。按 `q.knowledge_point_id`
# 分组会把同一个笔记本点当成「每套一个不同的点」，于是 `used_count` 恒为 1、
# `sets_since_last_use` 恒为 1、与 `nkp.id` 一个都对不上——全员 `n=0`、`weak=0.5`，
# 选点静默退化成「全都没考过」的随机（**不报错**）。
#
# `sets_ordered` 必须排掉当前这一套（`id <> :set_id`）：套卡行在建卡时就插进去了，算进
# 排名它永远是 `set_index = 1`，于是「上一套考过」变成 2、被读成 `decay(2)=0.8`——
# `decay(1)=0.5` 永远不会触发，「刚考过严格排最后」当场失效（`0.8 × 0.8 × 0.909 =
# 0.582 > 0.5`，刚考过的弱点会压过所有未考点）。排掉之后 `1 = 上一套` 才与施工单的映射
# 一致；`used` 那一段用 LEFT JOIN，让**本套**已有的题照样计进曝光（`MIN(NULL)` 被忽略，
# 套龄只由别的套决定）。
#
# `JOIN LATERAL ... WHERE c.file_id = ANY(:file_ids)` 的内连接顺手排掉两类点：「一条证据
# 都没有」与「证据都不在勾选的文件里」。点的文件归属按**证据块**判——套卡行是复制来的
# 快照，按它分组不是一回事。`ORDER BY c.chunk_index, c.id LIMIT 1` 让每个点只取一块
# 主证据，同一份材料每次取到同一块。
#
# `:window` 是 `WEAKNESS_WINDOW = 3`：只看最近 3 次作答，所以 `weak ∈ [0.2, 0.8]`。
# 它由调用方传：那是选点策略的数，不是存储细节。
POINT_CANDIDATES_SQL = f"""
    WITH sets_ordered AS (
        SELECT id,
               ROW_NUMBER() OVER (ORDER BY created_at DESC, id DESC) AS set_index
          FROM quiz_sets
         WHERE notebook_id = :notebook_id
           AND id <> :set_id
    ),
    attempts AS (
        SELECT k.point_id AS point_id,
               h.is_correct,
               ROW_NUMBER() OVER (
                   PARTITION BY k.point_id
                   ORDER BY h.created_at DESC, h.attempt_number DESC
               ) AS rn
          FROM user_quiz_history h
          JOIN quizzes q ON q.id = h.quiz_id
          JOIN quiz_set_knowledge_points k ON k.id = q.knowledge_point_id
         WHERE h.user_id = :user_id
           AND h.notebook_id = :notebook_id
           AND h.judge_status = 'done'
           AND k.point_id IS NOT NULL
    ),
    recent AS (
        SELECT point_id,
               SUM(CASE WHEN NOT is_correct THEN 1 ELSE 0 END) AS wrong,
               COUNT(*) AS n
          FROM attempts
         WHERE rn <= :window
         GROUP BY point_id
    ),
    used AS (
        SELECT k.point_id AS point_id,
               MIN(so.set_index) AS sets_since_last_use,
               COUNT(*)          AS used_count
          FROM quizzes q
          JOIN quiz_set_knowledge_points k ON k.id = q.knowledge_point_id
          LEFT JOIN sets_ordered so ON so.id = q.set_id
         WHERE k.point_id IS NOT NULL
         GROUP BY k.point_id
    ),
    ev AS (
        SELECT e.point_id AS point_id,
               c.file_id   AS file_id,
               c.section_idx AS section_idx,
               c.page_number AS page_number,
               c.heading_path AS heading_path,
               ROW_NUMBER() OVER (
                   PARTITION BY e.point_id ORDER BY c.chunk_index, c.id
               ) AS rn
          FROM knowledge_point_evidence e
          JOIN chunks c ON c.id = e.chunk_id
         WHERE {dialect.any_list("c.file_id", ":file_ids", cast="uuid")}
    )
    SELECT {dialect.cast("nkp.id", "text")}       AS point_id,
           nkp.name                              AS name,
           COALESCE(r.wrong, 0)                  AS wrong,
           COALESCE(r.n, 0)                      AS n,
           COALESCE(u.sets_since_last_use, 0)    AS sets_since_last_use,
           COALESCE(u.used_count, 0)             AS used_count,
           {dialect.cast("ev.file_id", "text")}   AS file_id,
           ev.section_idx                        AS section_idx,
           ev.page_number                        AS page,
           ev.heading_path                       AS heading_path
      FROM notebook_knowledge_points nkp
      LEFT JOIN recent r ON r.point_id = nkp.id
      LEFT JOIN used   u ON u.point_id = nkp.id
      JOIN ev ON ev.point_id = nkp.id AND ev.rn = 1
     WHERE nkp.notebook_id = :notebook_id
"""

# 若干点在哪几块里有证据（出题时的支撑材料）。**唯一**事实来源：老的「拿抽样池按
# (文件, 节) 现猜」换成证据表之后，题面讲的节与证据的节才对得上。
#
# `c.file_id = ANY(:file_ids)` 再限定一次：同一个点的证据可能落在没勾选的文件里（同一本
# 书的两个 PDF），那种块不该进这道题的 prompt。两个数组参数都带 `cast="uuid"`：asyncpg
# 推断不出 `:param` 的元素类型，不写强转就得靠调用方传对类型。
#
# 排序按 `(point_id, chunk_index, id)`，取前 N 段的截断由调用方做（每点几段是 prompt 预算，
# 不是存储细节）。
POINT_EVIDENCE_SQL = f"""
    SELECT {dialect.cast("e.point_id", "text")} AS point_id,
           {dialect.cast("c.id", "text")}       AS chunk_id,
           {dialect.cast("c.file_id", "text")}  AS file_id,
           c.page_number    AS page_number,
           c.section_idx    AS section_idx,
           c.heading_path   AS heading_path,
           c.content        AS content,
           COALESCE(nf.display_name, f.original_filename) AS doc_title
      FROM knowledge_point_evidence e
      JOIN chunks c ON c.id = e.chunk_id
      JOIN files f ON f.id = c.file_id
      LEFT JOIN notebook_files nf ON nf.file_id = c.file_id
           AND nf.notebook_id = :notebook_id
     WHERE {dialect.any_list("e.point_id", ":point_ids", cast="uuid")}
       AND {dialect.any_list("c.file_id", ":file_ids", cast="uuid")}
     ORDER BY e.point_id, c.chunk_index, c.id
"""

# 「这一块有文字」的判据。`btrim()` 只去空格，`"\n\t"` 这种整块空白的正文它算
# 「有内容」；`strip()` 才算得出「整块都是空白」。两侧各判一次就会不一致，不一致的
# 表现是「扫描件被判成有文字，白烧一次模型调用」。
#
# 用 `trim(x, <空白集合>)` 而不是正则：SQLite 没有 `regexp_replace`。空白集合是
# `dialect.trim_chars`（Python `str.strip()` 的**ASCII** 那部分：空格 / \t / \n / \r /
# \f / \v）。它与 `services/file_points_service._load_chunks` 的 `content.strip()`
# 是**同一个判据**：那条也写着交叉引用，改一边必须改另一边。
#
# 实测：真库 1752 块上老 `regexp_replace` 与新 `trim` 逐块判据一致。唯一的差在
# U+3000（全角空格）——老判据的 `\s` 认它、这套显式 ASCII 集合不认，而库里没有
# 「整块只有全角空格」的块（构造输入才有差异，见 `dialect.trim_chars`）。
_HAS_TEXT_SQL = dialect.has_text("c.content")

# 没有任何块 / 文件行不存在时的指纹。**恒定值**：0 块的文件，无论什么时候看都是
# 这个串，所以「0 块」这件事本身可以被指纹表达出来。
FINGERPRINT_EMPTY = "0:0:-1"

# 指纹：`{chunker_version}:{非空白块数}:{最大块号}`。
#
# `chunker_version` 取 `files.chunker_version`：重切会改这个号，于是「同块数、同最大
# 块号但换了一套切法」也能被认出来。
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


async def chunk_fingerprint(session, file_id: uuid.UUID) -> str:
    """这份文件当前的分块指纹（口径与 SQL 的唯一出处）。

    在类外面，是因为它有三个读者：写侧（`_store` 前后）、读侧（`ensure_file_points`）、
    以及 `migrations/026` 的回填。迁移脚本手里只有 session、没有仓库实例，而这条串
    必须由**同一份代码**算出来——两侧差一个字符，读侧就永远认为「文件变了」。

    `file_id` 是已经解析好的 UUID：字符串入参的解析是调用方（边界）的事。

    文件行不存在时返回 `FINGERPRINT_EMPTY`（与「0 块」同一个串）：调用方拿到的是一份
    可比较的事实，不是异常。
    """
    row = (
        await session.execute(
            text(CHUNK_FINGERPRINT_SQL), {"file_id": dialect.uuid_param(file_id)}
        )
    ).mappings().first()
    if row is None:
        return FINGERPRINT_EMPTY
    max_idx = row["max_idx"]
    return (
        f"{int(row['version'] or 0)}:{int(row['n'] or 0)}"
        f":{int(max_idx if max_idx is not None else -1)}"
    )


# ----------------------------------------------------------------------
# 写
# ----------------------------------------------------------------------

# 按笔记本串行化写入。事务级锁（`_xact`）随提交/回滚自动释放，进程崩了也不留死锁；
# `hashtext` 的碰撞只是让两本笔记本多排一次队，不影响正确性。
#
# PG 是 `pg_advisory_xact_lock(hashtext(:key))`；SQLite 返回 `SELECT 1`（单写者，
# 靠事务串行，不需要跨进程锁，见 `dialect.advisory_xact_lock`）。语句本身两边形状不同，
# 所以整条住在片段里；`exam_repository` 按文件的锁也 import 这一个常量，不抄第二份。

# 换证据：只删「本笔记本 + 本文件」自己的证据行。
#
# **不能**写成 `WHERE chunk_id IN (SELECT id FROM chunks WHERE file_id = :f)`：
# 一份文件可以被两本笔记本引用、chunks 是共用的，按 chunk_id 无差别删会把另一个
# 笔记本的点挖空，随后那次 GC 把它们全删掉。加 `point_id` 的归属条件才只动自己。
#
# 原来写的是 `DELETE ... USING notebook_knowledge_points p`：SQLite 没有 `USING`，
# 改成等价的 `point_id IN (SELECT p.id ...)`——`point_id` 非空且有外键，两种写法删的
# 是同一批行（PG 上逐行比对过，见施工记录）。
REPLACE_EVIDENCE_SQL = """
    DELETE FROM knowledge_point_evidence
     WHERE point_id IN (
               SELECT p.id
                 FROM notebook_knowledge_points p
                WHERE p.notebook_id = :notebook_id
           )
       AND chunk_id IN (
               SELECT c.id FROM chunks c WHERE c.file_id = :file_id
           )
"""

# 写点：INSERT 侧 `aliases` 传 `'[]'`（**不能传 NULL**：`jsonb || NULL` 返回 NULL，
# 合并的那一支会撞 NOT NULL）。
#
# 别名拼的是「本次进入的 name」，且只在它 ≠ 已有 `name` 时追加。`|| EXCLUDED.aliases`
# 那一版永远是空操作（INSERT 侧是 `[]`）；若改成把「本次 name」塞进 aliases 再并，
# 同一写法在两份课件各出现一次（最常见的合并场景）就会把主名记成假别名。
#
# 多一个「aliases 里已经有 EXCLUDED.name」的判断：同一对被合并的写法在第二次提炼时会再
# 进来一遍，没有它 aliases 会每次重提都长一格（S4 重切、失败重试都会重提）。它只是
# 「不重复追加」，不改变主名与别名的语义。
#
# 两处方言差异走片段（`@>` 判存在、`|| jsonb_build_array` 追加）。**语句不加
# `AS nkp` 别名**：SQLite 不支持 `INSERT INTO t AS alias`；DO UPDATE 里引用「既有行」
# 改用完整表名 `notebook_knowledge_points`，两种库都认。
_POINT_ALIASES = "notebook_knowledge_points.aliases"
_ALIASES_ALREADY_THERE = dialect.json_array_contains(_POINT_ALIASES, "EXCLUDED.name")
_ALIASES_APPEND = dialect.json_array_append(_POINT_ALIASES, "EXCLUDED.name")

UPSERT_POINT_SQL = f"""
    INSERT INTO notebook_knowledge_points
        (id, notebook_id, point_key, name, aliases, created_at)
    VALUES
        (:id, :notebook_id, :point_key, :name,
         {dialect.cast("'[]'", "json")}, :created_at)
    ON CONFLICT (notebook_id, point_key) DO UPDATE SET
        aliases = CASE
            WHEN notebook_knowledge_points.name = EXCLUDED.name
                THEN notebook_knowledge_points.aliases
            WHEN {_ALIASES_ALREADY_THERE}
                THEN notebook_knowledge_points.aliases
            ELSE {_ALIASES_APPEND}
        END
    RETURNING id, name
"""

ADD_EVIDENCE_SQL = """
    INSERT INTO knowledge_point_evidence (id, point_id, chunk_id, created_at)
    VALUES (:id, :point_id, :chunk_id, :created_at)
    ON CONFLICT (point_id, chunk_id) DO NOTHING
"""

# 共享点的 GC：删掉本笔记本里**一条证据都没有**的点。
#
# 必须和写证据在同一个事务、同一把 advisory lock 之内：另一个文件的提炼若正处在
# 「点已插入、证据还没写」的中间态，这条 DELETE 会把它刚建的点删掉（READ COMMITTED
# 看不到未提交的行）。锁把这一段串起来之后，这条 SQL 只可能看到完整的结果。
#
# `AS p` 的 `AS` 不能省：SQLite 的 DELETE 只认带 `AS` 的目标表别名（`DELETE FROM t p`
# 在那边是语法错），PG 两种写法都收。
GC_ORPHAN_POINTS_SQL = """
    DELETE FROM notebook_knowledge_points AS p
     WHERE p.notebook_id = :notebook_id
       AND NOT EXISTS (
           SELECT 1 FROM knowledge_point_evidence e WHERE e.point_id = p.id
       )
"""

# 提炼成功：`extracted_at` 由调用方给（主机的钟），`retry_count` 归零、错误清空。
RECORD_SUCCESS_SQL = """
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

# 覆盖写法（不动 `retry_count`）：进度、终态、废弃态都走它。
# `extracted_at` 写 NULL：只要有进度或终态要覆盖，上一次的成功时间就不该留着。
OVERWRITE_STATE_SQL = """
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

# 记一次失败：`retry_count + 1`（新行从 1 起）。次数与判断都只在这一列上，
# `error_message` 只是自由文本，不承载「能不能重试」。
RECORD_FAILURE_SQL = """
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

GAVE_UP_WHEN_EXHAUSTED_SQL = """
    UPDATE notebook_knowledge_extractions
       SET status = :gave_up
     WHERE notebook_id = :notebook_id
       AND file_id = :file_id
       AND retry_count >= :max_retries
"""

CURRENT_STATUS_SQL = (
    "SELECT status FROM notebook_knowledge_extractions"
    " WHERE notebook_id = :notebook_id AND file_id = :file_id"
)

# 把已经用尽次数的行补齐终态（幂等：重复调用写同一个值）。
# 指纹与错误文案用 COALESCE：已有值不覆盖，只补空缺。
MARK_GAVE_UP_SQL = """
    UPDATE notebook_knowledge_extractions
       SET status = :gave_up,
           extracted_at = NULL,
           chunks_fingerprint = COALESCE(
               chunks_fingerprint, :fingerprint
           ),
           error_message = COALESCE(error_message, :error)
     WHERE notebook_id = :notebook_id AND file_id = :file_id
"""


class KnowledgePointRepository:
    """notebook_knowledge_points / evidence / extractions 三条表的读写。

    方法名是领域操作，不是「一条语句一个方法」的翻译层：`replace_evidence` 是
    「换掉这份文件在本笔记本里的证据」，`gc_orphan_points` 是「回收本笔记本里一条
    证据都没有的点」。`_store` 那条事务里五步的顺序与锁的边界留在 service 里，
    因为那正是它的正确性依据。
    """

    # -- 读 -----------------------------------------------------------

    async def list_contributions(
        self, session, *, notebook_id: uuid.UUID, file_id: uuid.UUID
    ) -> list[dict]:
        """这份文件在**这本笔记本里**贡献的点（每条带主证据与 `shared`）。"""
        rows = (
            await session.execute(
                text(CONTRIBUTIONS_SQL),
                {
                    "notebook_id": dialect.uuid_param(notebook_id),
                    "file_id": dialect.uuid_param(file_id),
                },
            )
        ).mappings().all()
        return [dict(row) for row in rows]

    async def list_chunks(self, session, file_id: uuid.UUID) -> list[dict]:
        """这份文件的内容块（按文档序，未过滤纯空白块——那一步在 service 里）。"""
        rows = (
            await session.execute(
                text(CHUNKS_SQL), {"file_id": dialect.uuid_param(file_id)}
            )
        ).mappings().all()
        return [dict(row) for row in rows]

    async def get_extraction_state(
        self, session, *, notebook_id: uuid.UUID, file_id: uuid.UUID
    ) -> dict | None:
        """这份资料在**这本笔记本里**的状态行（主键是 `(notebook_id, file_id)`）。

        `chunks_fingerprint` 一起读出来，读侧要拿它和当前块比对。它与当前指纹是**两次
        查询**（`ensure_file_points` 各取一次）：中间那一刻若恰好重切，会拿到一对不匹配
        的值 → 判「文件变了」→ 重提一次。方向是安全的（多重提而不是漏提）。
        """
        row = (
            await session.execute(
                text(STATE_SQL),
                {
                    "notebook_id": dialect.uuid_param(notebook_id),
                    "file_id": dialect.uuid_param(file_id),
                },
            )
        ).mappings().first()
        return dict(row) if row is not None else None

    async def list_contributed_point_ids(
        self, session, *, notebook_id: uuid.UUID, file_id: uuid.UUID
    ) -> list[str]:
        """这份文件贡献的 point_id，按该文件内主证据的文档序。"""
        rows = (
            await session.execute(
                text(POINT_IDS_SQL),
                {
                    "notebook_id": dialect.uuid_param(notebook_id),
                    "file_id": dialect.uuid_param(file_id),
                },
            )
        ).all()
        return [str(row[0]) for row in rows]

    async def point_candidates(
        self,
        session,
        *,
        set_id: uuid.UUID,
        notebook_id: uuid.UUID,
        user_id: str,
        file_ids: Sequence[str],
        weakness_window: int,
    ) -> list[dict]:
        """这本笔记本里每个点的一行状态，供选点用（SQL 形状与陷阱见常量前的注释）。

        `set_id` 是**正在出的这一套**：它只用来把自己从套龄排名里排掉，不参与分组。
        `file_ids` 是这次勾选的范围，空列表由调用方短路（一条 `ANY('{}')` 也能返回空集，
        但没必要为「一份都没勾」开一个事务）。`weakness_window` 是薄弱因子的窗口，由调用
        方给（策略归 service，存储只照它算）。
        """
        rows = (
            (
                await session.execute(
                    text(POINT_CANDIDATES_SQL),
                    {
                        "notebook_id": dialect.uuid_param(notebook_id),
                        "user_id": user_id,
                        "file_ids": dialect.any_param(list(file_ids)),
                        "set_id": dialect.uuid_param(set_id),
                        "window": int(weakness_window),
                    },
                )
            )
            .mappings()
            .all()
        )
        return [dict(row) for row in rows]

    async def point_evidence(
        self,
        session,
        *,
        point_ids: Sequence[str],
        file_ids: Sequence[str],
        notebook_id: uuid.UUID,
    ) -> list[dict]:
        """这些点在勾选范围内的证据块（按点与块号升序，不截断——每点几段由调用方定）。

        `notebook_id` 只影响 `doc_title`：同一份文件可能被几本笔记本引用，显示名是**这本
        笔记本**里的那个，取不到就退回原始文件名。
        """
        rows = (
            (
                await session.execute(
                    text(POINT_EVIDENCE_SQL),
                    {
                        "point_ids": dialect.any_param(list(point_ids)),
                        "file_ids": dialect.any_param(list(file_ids)),
                        "notebook_id": dialect.uuid_param(notebook_id),
                    },
                )
            )
            .mappings()
            .all()
        )
        return [dict(row) for row in rows]

    # -- 写（事务由调用方掌握） ---------------------------------------

    async def lock_notebook(self, session, notebook_id: uuid.UUID) -> None:
        """在**当前事务**里按笔记本串行化写入（提交/回滚时自动释放）。"""
        await session.execute(text(ADVISORY_LOCK_SQL), {"key": str(notebook_id)})

    async def replace_evidence(
        self, session, *, notebook_id: uuid.UUID, file_id: uuid.UUID
    ) -> None:
        """删掉这份文件在这本笔记本里已有的证据（别的笔记本、别的文件都不动）。"""
        await session.execute(
            text(REPLACE_EVIDENCE_SQL),
            {
                "notebook_id": dialect.uuid_param(notebook_id),
                "file_id": dialect.uuid_param(file_id),
            },
        )

    async def upsert_point(
        self,
        session,
        *,
        point_id: uuid.UUID,
        notebook_id: uuid.UUID,
        point_key: str,
        name: str,
        created_at: datetime,
    ) -> dict:
        """写一个点（或撞唯一键时只追加别名），返回落库后的 `{id, name}`。

        `name` 不是主名时返回的 `name` 仍是**已有主名**——调用方据此判断「这一次的
        写法被并进了哪个主名」并留痕。
        """
        row = (
            await session.execute(
                text(UPSERT_POINT_SQL),
                {
                    "id": dialect.uuid_param(point_id),
                    "notebook_id": dialect.uuid_param(notebook_id),
                    "point_key": point_key,
                    "name": name,
                    "created_at": created_at,
                },
            )
        ).mappings().first()
        return dict(row)

    async def add_evidence(
        self,
        session,
        *,
        evidence_id: uuid.UUID,
        point_id: uuid.UUID,
        chunk_id: uuid.UUID,
        created_at: datetime,
    ) -> None:
        """记一条「这个点在这个块里出现过」（重复写不报错）。"""
        await session.execute(
            text(ADD_EVIDENCE_SQL),
            {
                "id": dialect.uuid_param(evidence_id),
                "point_id": dialect.uuid_param(point_id),
                "chunk_id": dialect.uuid_param(chunk_id),
                "created_at": created_at,
            },
        )

    async def gc_orphan_points(self, session, notebook_id: uuid.UUID) -> None:
        """回收本笔记本里一条证据都没有的点（必须在写证据的同一事务里）。"""
        await session.execute(
            text(GC_ORPHAN_POINTS_SQL),
            {"notebook_id": dialect.uuid_param(notebook_id)},
        )

    async def record_success(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        file_id: uuid.UUID,
        status: str,
        extracted_at: datetime,
        batch_total: int,
        batch_done: int,
        truncated: bool,
        fingerprint: str | None,
    ) -> None:
        """一次提炼成功的落库：`extracted_at` 用调用方的时间、`retry_count` 归零。"""
        await session.execute(
            text(RECORD_SUCCESS_SQL),
            {
                "notebook_id": dialect.uuid_param(notebook_id),
                "file_id": dialect.uuid_param(file_id),
                "status": status,
                "extracted_at": extracted_at,
                "batch_total": batch_total,
                "batch_done": batch_done,
                "truncated": truncated,
                "fingerprint": fingerprint,
            },
        )

    async def overwrite_state(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        file_id: uuid.UUID,
        status: str,
        batch_total: int,
        batch_done: int,
        truncated: bool,
        fingerprint: str | None,
        error_message: str | None,
    ) -> None:
        """覆盖状态行（进度 / 终态 / 废弃态），**不动 `retry_count`**。"""
        await session.execute(
            text(OVERWRITE_STATE_SQL),
            {
                "notebook_id": dialect.uuid_param(notebook_id),
                "file_id": dialect.uuid_param(file_id),
                "status": status,
                "batch_total": batch_total,
                "batch_done": batch_done,
                "truncated": truncated,
                "fingerprint": fingerprint,
                "error_message": error_message,
            },
        )

    async def record_failure(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        file_id: uuid.UUID,
        status: str,
        error_message: str | None,
        batch_total: int,
        batch_done: int,
        truncated: bool,
        fingerprint: str | None,
        gave_up_status: str,
        max_retries: int,
    ) -> str:
        """记一次失败并回报落库后的最终 `status`。

        三条语句在同一个事务里：`retry_count + 1` 与 `>= max_retries` 的判断放在同一
        处（SQL），不会出现「算的时候是 1、写的时候是 2」这种两处各算一遍的漂移。
        """
        await session.execute(
            text(RECORD_FAILURE_SQL),
            {
                "notebook_id": dialect.uuid_param(notebook_id),
                "file_id": dialect.uuid_param(file_id),
                "status": status,
                "batch_total": batch_total,
                "batch_done": batch_done,
                "truncated": truncated,
                "fingerprint": fingerprint,
                "error_message": error_message,
            },
        )
        await session.execute(
            text(GAVE_UP_WHEN_EXHAUSTED_SQL),
            {
                "gave_up": gave_up_status,
                "notebook_id": dialect.uuid_param(notebook_id),
                "file_id": dialect.uuid_param(file_id),
                "max_retries": max_retries,
            },
        )
        final = (
            await session.execute(
                text(CURRENT_STATUS_SQL),
                {
                    "notebook_id": dialect.uuid_param(notebook_id),
                    "file_id": dialect.uuid_param(file_id),
                },
            )
        ).scalar()
        return str(final)

    async def mark_gave_up(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        file_id: uuid.UUID,
        gave_up_status: str,
        error: str | None,
        fingerprint: str | None,
    ) -> None:
        """把已经用尽次数的行补齐终态（幂等：重复调用写同一个值）。"""
        await session.execute(
            text(MARK_GAVE_UP_SQL),
            {
                "gave_up": gave_up_status,
                "notebook_id": dialect.uuid_param(notebook_id),
                "file_id": dialect.uuid_param(file_id),
                "fingerprint": fingerprint,
                "error": error,
            },
        )

    # ---------------------------------------------------------------- 题目证据
    # `knowledge_point_evidence` 属于 files 表；试卷分类（exam）只决定「哪道题考哪个点」，
    # 落库仍走这里——一张表的写入口只能有一个模块。

    async def forget_question_links(self, session, *, notebook_id, file_id) -> None:
        """删掉「这卷的题 × 这本笔记本的点」已有的映射（别的笔记本/文件不动）。

        不能省：`ON CONFLICT DO NOTHING` 只增不减，第二次分类给出另一组点时会把两次
        并集到一起，一道题就挂了两份点。
        """
        await session.execute(
            text(
                """
                DELETE FROM knowledge_point_evidence
                 WHERE exam_question_id IN (
                           SELECT id FROM exam_questions WHERE file_id = :file_id
                       )
                   AND point_id IN (
                           SELECT id FROM notebook_knowledge_points
                            WHERE notebook_id = :notebook_id
                       )
                """
            ),
            {"file_id": file_id, "notebook_id": notebook_id},
        )

    async def add_question_links(self, session, *, links, created_at) -> None:
        """写「这些题考这个点」的映射行；已存在的（点, 题）静默跳过。

        逐行一条 INSERT：`ON CONFLICT DO NOTHING` 只挡「(点, 题) 已存在」，别的约束
        撞了就该当场炸，批量发送会把「是哪一行」糊成整批的结果。
        """
        for point_id, question_id in links:
            await session.execute(
                text(
                    """
                    INSERT INTO knowledge_point_evidence
                        (id, point_id, chunk_id, exam_question_id, created_at)
                    VALUES (:id, :point_id, NULL, :question_id, :created_at)
                    ON CONFLICT (point_id, exam_question_id) DO NOTHING
                    """
                ),
                {
                    "id": uuid.uuid4(),
                    "point_id": point_id,
                    "question_id": question_id,
                    "created_at": created_at,
                },
            )
