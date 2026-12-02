from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy import JSON, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import declarative_base
from sqlalchemy.types import TypeDecorator
from datetime import datetime, timezone
import uuid

Base = declarative_base()


# ---------------------------------------------------------------------------
# 跨方言类型（唯一出处）
#
# PostgreSQL 是线上形态，SQLite 是本地形态。这三样在两者上 DDL 不同，放在这里
# 一处声明，模型文件里只写别名：
# - ``UuidCol``：PG 落 uuid，SQLite 落 CHAR(32)（32 位十六进制，无横线）
# - ``JSONCol``：PG 落 jsonb，SQLite 落 JSON 文本
# - ``EmbeddingVector``：PG 落 vector(2048)，SQLite 落 JSON 文本（本地检索走 Python 余弦）
#
# 参数层面的规范化不在这里：那是 ``storage/dialect.py`` 的事（uuid 一律 hex、
# 时间一律 UTC 带微秒），模型只负责列的形状。
# ---------------------------------------------------------------------------
UuidCol = Uuid()
JSONCol = JSON().with_variant(JSONB(), "postgresql")


class EmbeddingVector(TypeDecorator):
    """2048 维向量列：PG 用 pgvector，SQLite 存 JSON 文本。"""

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            from pgvector.sqlalchemy import Vector

            return dialect.type_descriptor(Vector(2048))
        return dialect.type_descriptor(JSON())


def _utcnow_aware() -> datetime:
    """timestamptz 列的默认值：asyncpg 把 naive datetime 当本地时间，必须带时区。"""
    return datetime.now(timezone.utc)


class User(Base):
    """账号表（密码只存 bcrypt 哈希）"""
    __tablename__ = "users"
    
    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    username = Column(String(100), nullable=False, unique=True, index=True)
    hashed_password = Column(String(255), nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


# ==========================================================================
# 用户长期偏好（纯内部状态）
#
# 整份 Markdown 就是全部状态：写是它、读也是它，没有 API、没有 UI、没有逐条 id，
# 纠错只靠对话。review_state 记录「每本笔记本复盘到哪条消息」，是复盘的游标。
#
# 用户身份一律是 JWT 里的 username（varchar），而 users.id 是 UUID——全库的
# user_id 列都取前者。所以两处外键挂在 users.username（唯一约束）上，而不是
# users.id；删号时由 ON DELETE CASCADE 连带清掉偏好与游标。
# ==========================================================================


class PreferenceDoc(Base):
    """用户偏好全文（每人一份）。version 是乐观锁，每次提交 +1。"""
    __tablename__ = "preference_docs"

    user_id = Column(
        String(255),
        ForeignKey("users.username", ondelete="CASCADE"),
        primary_key=True,
    )
    content = Column(Text, nullable=False, default="", server_default=text("''"))
    version = Column(Integer, nullable=False, default=0, server_default=text("0"))
    updated_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow_aware
    )


class PreferenceReviewState(Base):
    """某用户在某笔记本里的复盘游标：只推进到「实际喂给复盘 LLM 的最后一条」。"""
    __tablename__ = "preference_review_state"

    user_id = Column(
        String(255),
        ForeignKey("users.username", ondelete="CASCADE"),
        primary_key=True,
    )
    notebook_id = Column(
        UuidCol,
        ForeignKey("notebooks.id", ondelete="CASCADE"),
        primary_key=True,
    )
    reviewed_through_message_id = Column(UuidCol, nullable=False)
    reviewed_through_created_at = Column(DateTime(timezone=True), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow_aware
    )


# ==========================================================================
# 数据模型（ADR-001）：文档归属从「用户」改为「笔记本」，对话消息入库
#
# 旧的 documents / document_chunks / sessions / conversation_checkpoints
# 四张表与对应模型已删除（迁移见 migrations/002_drop_legacy_tables.py）。
# 对话历史直接用 messages 表，不用 LangGraph checkpointer 存图状态——每轮从
# messages 表重建上下文，见 services/chat_service.py。
#
# 「会话」这一层已经不存在（migrations/011_merge_conversations_into_notebooks.py）：
# 一个笔记本就是一段对话，notebook 同时承担归属容器与对话主体的角色。列表排序、
# 置顶、归档都落在 notebooks 上，messages / generation_runs 直接挂 notebook_id。
# ==========================================================================


class Notebook(Base):
    """笔记本：文档与会话的归属容器，也是对话本身（两者已合并）"""
    __tablename__ = "notebooks"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    user_id = Column(String(255), nullable=False)  # JWT 里的 username
    title = Column(String(200), nullable=False)
    # 是否置顶。列表排序口径见 services/notebook_service.py：
    # is_pinned DESC, COALESCE(last_message_at, updated_at) DESC
    is_pinned = Column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # 归档时间：NULL = 未归档，非空 = 已归档。归档只影响前端分组，不删数据，
    # 笔记本也不会从列表里消失（排序口径与不归档时一致）。
    archived_at = Column(DateTime)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    # 上传 / 重命名会动它；聊天不动它（聊天只写 last_message_at）
    updated_at = Column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )
    # 最后一次对话的时间；从没聊过的笔记本是 NULL（排序时回落到 updated_at）
    last_message_at = Column(DateTime)

    __table_args__ = (Index("ix_notebooks_user", "user_id"),)


class DocumentFile(Base):
    """上传文件（按用户 + sha256 内容寻址去重）。

    表名 files 沿用 ADR-001；类名带 Document 前缀是为了不和 Python 的
    file 概念、以及 parses 里的 file_path 混淆。
    """
    __tablename__ = "files"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    user_id = Column(String(255), nullable=False)
    sha256 = Column(String(64), nullable=False)
    original_filename = Column(String(500), nullable=False)
    doc_type = Column(String(20), nullable=False)  # pdf / docx / md / markdown / txt
    # 用途：material = 课件（切块 + 向量化）；exam = 试卷/作业（按页存原文，不向量化）
    # server_default 不能省：migrations/010 加列时带了 DEFAULT 'material'，走迁移的
    # 老库有库级默认值，走 create_all 的新库没有。少了它，任何裸 SQL 插 files
    # （例如 migrations/001 的回填）在新建库上都会撞 NOT NULL。
    category = Column(
        String(16), nullable=False, default="material", server_default="material"
    )
    file_path = Column(String(1000), nullable=False)
    size = Column(BigInteger, nullable=False)
    # 切法版本：1 = 老参数（800/100/300、任意切点），2 = 结构化切分（400/0/120、标点对齐）。
    # server_default 不能省，理由同 category：老库走迁移 021 拿到的是库级默认值 1，
    # 新库走 create_all 拿的是这里的 server_default，两边必须都是 1。
    chunker_version = Column(
        SmallInteger, nullable=False, default=1, server_default="1"
    )
    # 结构从哪来：heading（Markdown 的 #）/ outline（DOCX 的 w:outlineLvl）/ none。
    # NULL 表示「这份文件没做过结构提取」（迁移 021 之前的老数据），与 none 不同。
    structure_source = Column(String(16))
    # 页图抽过没有：NULL = 没抽过（S2 之前的老数据），1 = 按 S2 的抽法抽过。
    # 与 structure_source 同一个理由：图在 page_images 里，0 行既可能是「这页没图」，
    # 也可能是「这份文件没做过这件事」，靠这一列区分（老文件不许假装 0 张图）。
    image_extraction_version = Column(SmallInteger)
    # 试卷的出题单元（迁移 028）：NULL = 还没切过题 / 切不动，`by_question` = 按题，
    # `by_page` = 按页（与切题功能上线前完全一致）。
    #
    # NULL 是一个**真实的三态**，不是「默认按页」：出题时看到 NULL 才会现场补切一次，
    # 而 `by_page` 表示「已经试过了，这卷切不动」。合并成一个值会让每次出题都重试一份
    # 扫描件。
    exam_layout = Column(String(16))
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        # 同一用户、同一用途下同一份内容只存一份；用途不同各存一份
        UniqueConstraint(
            "user_id", "sha256", "category", name="uq_files_user_sha_category"
        ),
        Index("ix_files_user", "user_id"),
    )


class Chunk(Base):
    """文件切片（向量检索单位）。file 删除时由外键级联删除。

    注意：这里刻意不建向量索引。
    1) pgvector 的 ivfflat / hnsw 索引对 vector 类型上限是 2000 维，
       而智谱 embedding-3 是 2048 维，直接建会报
       "column cannot have more than 2000 dimensions for ivfflat index"。
    2) ivfflat 还要求表里先有数据（要先做 k-means 训练），建表时就创建本身也不对。
    当前数据量下走精确检索（seq scan + <=>）完全够用。
    数据量上来后的两条正路：
      a) 半精度索引，存储仍是 float32：
         CREATE INDEX ON chunks USING hnsw
           ((embedding::halfvec(2048)) halfvec_cosine_ops);
         （halfvec 上限 4000 维，这是 pgvector 官方推荐的 >2000 维做法）
      b) 降维：embedding-3 支持 output dimensions，截到 1024 维再用普通索引
    """
    __tablename__ = "chunks"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    file_id = Column(
        UuidCol,
        ForeignKey("files.id", ondelete="CASCADE"),
        nullable=False,
    )
    chunk_index = Column(Integer, nullable=False)
    content = Column(Text, nullable=False)
    embedding = Column(EmbeddingVector)  # 智谱 embedding-3 维度
    page_number = Column(Integer)
    # 这一块属于文件的第几节（0 起，按文档顺序）。NULL = 老数据或该格式没有结构。
    section_idx = Column(Integer)
    # 这一节的路径，例如 "第3章 词法分析 > 3.1 词法分析程序"。NULL = 同上。
    # 它不进 embedding 文本（S1 只做切分，breadcrumb 拼进向量是 S3 的事）。
    heading_path = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (Index("ix_chunks_file", "file_id"),)


class PageImage(Base):
    """PDF 某页里的一张图（S2）。文件删除时由外键级联删除。

    为什么不是 `chunks.image_count`：图像型页切出 **0 块**（441 页教材里 432 页），
    `chunks` 上没有行可以挂张数；一页还可能有多块，同一个数字写进每一块会重复计数。
    所以图属于（文件, 页），一页 N 行，`page_number` 的口径与 `chunks.page_number`
    和 `quizzes.source_pages` 一致（1 起）。

    `width/height` 是**落盘**尺寸（长边 >512 已被 clamp），`source_width/height` 是
    源图像的像素尺寸（未缩放）——少了后两列，「哪些图该重抽高清」就筛不出来。
    `bytes` 是列名，与迁移 023 逐字一致（`bytes` 是 SQL 里的普通标识符）。
    """

    __tablename__ = "page_images"

    file_id = Column(
        UuidCol,
        ForeignKey("files.id", ondelete="CASCADE"),
        primary_key=True,
    )
    page_number = Column(Integer, primary_key=True)
    # 该页内的下标，0 起，只用来区分同一页的多张
    image_index = Column(SmallInteger, primary_key=True)
    width = Column(SmallInteger, nullable=False)
    height = Column(SmallInteger, nullable=False)
    source_width = Column(Integer, nullable=False)
    source_height = Column(Integer, nullable=False)
    bytes = Column(Integer, nullable=False)
    # 落盘扩展名：png / jpeg / jpx / jpg。原字节直存时跟着源走，渲染出来的一律 jpg
    ext = Column(String(10), nullable=False)
    # 这条图是怎么来的：page-bitmap / bitmap-region / vector-region
    source = Column(String(16), nullable=False)

    __table_args__ = (
        # 与 migrations/023 的索引名逐字一致：老库走迁移、新库走 create_all
        Index("ix_page_images_file", "file_id", "page_number"),
    )


class NotebookFile(Base):
    """笔记本 ↔ 文件 的引用关系。

    引用计数语义：一个 file 可以被多个笔记本引用；关系全部删完后才删
    files 行与 chunks。display_name 存「本笔记本内上传时的名字」，
    空则回落到 files.original_filename。
    """
    __tablename__ = "notebook_files"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    notebook_id = Column(
        UuidCol,
        ForeignKey("notebooks.id", ondelete="CASCADE"),
        nullable=False,
    )
    file_id = Column(
        UuidCol,
        ForeignKey("files.id", ondelete="CASCADE"),
        nullable=False,
    )
    display_name = Column(String(500))
    # 是否参与本笔记本的检索。默认启用；用户可以临时停用而不必删文件
    # （删文件会连带影响其他引用同一份内容的笔记本）。
    is_enabled = Column(Boolean, default=True, nullable=False, server_default=text("true"))
    added_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("notebook_id", "file_id", name="uq_notebook_file"),
        Index("ix_nf_file", "file_id"),
    )


# 终态词表在 domain.py（存储、执行器、接口三处共用，谁都不能独占语义）。
# 这里 re-export，避免已有 `from storage.models import MESSAGE_STATUS_OK` 全部改导入。
from domain import (  # noqa: E402  (放在模型定义附近便于就近阅读)
    MESSAGE_STATUS_FAILED,
    MESSAGE_STATUS_INTERRUPTED,
    MESSAGE_STATUS_OK,
    RUN_STATUS_COMPLETED,
    RUN_STATUS_FAILED,
    RUN_STATUS_INTERRUPTED,
)


class Message(Base):
    """对话消息（role=user/assistant；assistant 行带引用来源）

    status / error_code 是 migration 008 加的终态列。写入走 write_turn 的整轮一次
    写入：成功行显式写 'ok'，失败行写 'failed' + 错误码（ADR-002 切片三 B1），
    提问行则靠列的 DEFAULT 落成 'ok'。
    """
    __tablename__ = "messages"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    notebook_id = Column(
        UuidCol,
        ForeignKey("notebooks.id", ondelete="CASCADE"),
        nullable=False,
    )
    role = Column(String(20), nullable=False)
    content = Column(Text, nullable=False)
    sources = Column(JSONCol)
    # 本轮经过的处理阶段（中文文案，按到达顺序）。只对 assistant 行有意义。
    # 不持久化的话，点开历史会话就看不到「本轮流程」——它原先只活在前端内存里。
    stages = Column(JSONCol)
    # 本轮选中的工具名（如 ["knowledge_explainer", "quiz_generator"]）。
    # 原先只出现在 done 帧里，历史会话回看时工具列表会丢。只对 assistant 行有意义。
    selected_tools = Column(JSONCol)
    # 这条**提问**当时只在哪些资料里检索（迁移 031）。NULL = 全部资料
    # （老数据没有「范围」这个概念，与省略/空数组同义）；数组 = 当时的范围。
    # 不落库的话，刷新页面后「重新生成」会退回全部资料——用户问的还是同一句话。
    file_ids = Column(JSONCol)
    # 这条消息的终态：ok / failed / interrupted。默认 'ok'：整轮一次写入的旧数据
    # 与现有写路径都不显式写它，靠列默认值落成完成态（migration 008）。
    status = Column(
        String(16),
        nullable=False,
        default=MESSAGE_STATUS_OK,
        server_default=text("'ok'"),
    )
    # 失败原因码（upstream_5xx / timeout_chunk / timeout_total …），只有非 ok 才有
    error_code = Column(String(32))
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (Index("ix_messages_notebook", "notebook_id", "created_at"),)


class GenerationRun(Base):
    """一次生成的终态记录（ADR-002 §二.6 / 原 agent 计划 §1.2（已并入实现））。

    **只写终态**（completed / failed），从不预写 running：没有 running 行就没有
    「重启后永远活着的假行」，因此不需要心跳、不需要 60s 扫描器、不需要启动恢复。
    可回答的数字只有三个：失败率、首字 P50/P90、attempts 分布。

    message_id 可空且唯一：一轮失败但库里没有对应消息行时（重新生成失败只写
    run，不动 messages），这一列就是 NULL；PG 的唯一约束不限制多行 NULL。

    notebook_id 带外键（ON DELETE CASCADE）：删笔记本时运行记录跟着走。旧表刻意
    没有外键，删会话后残留的 run 行清不掉，删除后 generation_runs 不归零——那是
    已知 bug，migrations/011 补上了这个约束。
    """
    __tablename__ = "generation_runs"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    notebook_id = Column(
        UuidCol,
        ForeignKey("notebooks.id", ondelete="CASCADE"),
        nullable=False,
    )
    message_id = Column(UuidCol, unique=True)
    status = Column(String(16), nullable=False)  # completed / failed
    error_code = Column(String(32))
    # 同一提问重试多次时递增（口径见 agent-plan-v1 §5-1）
    attempt_no = Column(Integer, nullable=False, default=1, server_default=text("1"))
    # 本轮走了几步（生成 / 工具往返）。工具循环落地前恒为 1（migration 009）。
    step_count = Column(Integer, nullable=False, default=1, server_default=text("1"))
    first_token_ms = Column(Integer)
    total_ms = Column(Integer)
    frame_count = Column(Integer)
    # server_default 与 migration 008 的 DEFAULT now() 对齐：走裸 SQL 的写入方
    # 也能拿到时间（注意那是服务器时区的 timestamptz 换算值，写入方应显式传 UTC）。
    created_at = Column(
        DateTime,
        nullable=False,
        default=datetime.utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )


# ==========================================================================
# 题目集功能（B 阶段）
#
# quiz_sets:   一次出题 = 一张套卡（产物区唯一实体，状态机在此表上）
# quizzes:     题目（material_quiz + past_exam_quiz 合并后的一张表）
# user_quiz_history: 用户做题历史（记录每次尝试、attempt_number 由后端自动算）
#
# 旧表 material_quiz / past_exam_quiz / quiz_generation_job 仍留在库里（016 只做
# 加法，删表是 017），但新代码只读写 quiz_sets / quizzes。
# ==========================================================================


class QuizSet(Base):
    """试题集：一次出题产出的那张卡。

    `status` 只有 `services/quiz_set_service.py` 里的**四条写入 SQL** 能改
    （`transition()`、`claim()` / `claim_next()`、`reclaim_expired()`、
    `finish_satisfied()`），每条都带自己的守卫，都不接受无条件的
    `WHERE id = :id`。别处直接写 status 正是旧 quiz_generation_job 出过的毛病。
    """

    __tablename__ = "quiz_sets"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    notebook_id = Column(
        UuidCol,
        ForeignKey("notebooks.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id = Column(String(255), nullable=False)
    title = Column(String(200), nullable=False)
    # material（课件题）/ past_exam（试卷题）：原来两张表的差异收敛到这里
    source = Column(String(20), nullable=False)
    # 这次出题勾选了哪几份文件（进队列时定下，worker 靠它决定抽样范围）。
    # NULL = 没走「按资料出题」（老套卡、直接建卡的调用方）；空数组没有意义，
    # 接口层已经把它解成「全部已启用课件」或 400，不会写出 []。
    source_file_ids = Column(JSONCol)
    # 用户给的出题方向（如「第 3 章 LR 分析」）。生成在另一个进程里跑，必须落库
    topic = Column(String(200))
    # 这套**允许**哪些题型（`single_choice` / `fill_blank` / `short_answer`）。
    # 它是生成前的输入：worker 在另一个进程里只认库里这一份，不落库就传不过去。
    # 每道题**实际出的**题型落在 `quizzes.quiz_type`（迁移 030）：`fill_blank` 与
    # `short_answer` 的 `options` 都是 NULL，这里没有第二份能推出来的东西。
    # `server_default` 与迁移 022 的 DEFAULT 逐字一致：走迁移的老库拿库级默认，
    # 走 `create_all` 的新库拿这里的 server_default，两条路径必须给出同一个值。
    quiz_types = Column(
        JSONCol, nullable=False, server_default=text("""'["single_choice","fill_blank"]'""")
    )
    # 本次出题的目标难度；归档集为 NULL（旧数据没有统一目标难度，不编造）。
    # Q1 起生成链路不再写它（新行恒 NULL），列留着只是因为它装着历史套卡的记录。
    difficulty = Column(String(10), nullable=True)
    requested_count = Column(Integer, nullable=False)
    generated_count = Column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    failed_count = Column(Integer, nullable=False, default=0, server_default=text("0"))
    # pending / running / completed / partial / failed / interrupted
    status = Column(String(20), nullable=False)
    # generated（LLM 出的）/ cloned（重练复制出来的）
    origin = Column(
        String(20), nullable=False, default="generated", server_default="generated"
    )
    error_message = Column(Text)
    auto_retries_used = Column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    created_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow_aware
    )
    started_at = Column(DateTime(timezone=True))
    completed_at = Column(DateTime(timezone=True))
    # 最后一次心跳的观测值。**不参与任何 WHERE**：判据只认 lease_expires_at。
    # 留这一列是为了在库里直接看出「进程最后一次报活是什么时候」。
    heartbeat_at = Column(DateTime(timezone=True))
    # ----- 认领与租约（migrations/019） ----------------------------------
    # 认领这张卡的进程身份，格式 主机名:pid:8位随机。心跳用等值比较（不用 LIKE）：
    # pid 会被复用，那 8 位随机串保证「重启后的同一个 pid」也匹配不上。
    owner = Column(String(80))
    # 认领代数：每次认领 +1，只在 SQL 里加（Python 先查后改就是丢失更新）。
    # 它只做条件写（fencing），不用来定位、不用来统计。
    lease_token = Column(BigInteger, nullable=False, default=0, server_default=text("0"))
    # 租约到期时刻，唯一参与过期判定的列。NULL 一律按「无限久以前」读
    # （COALESCE(lease_expires_at, '-infinity') < now()），否则老数据永久卡死。
    lease_expires_at = Column(DateTime(timezone=True))
    # lease_reclaims 只数「超租约回收」，不数用户重试；用户重试看 auto_retries_used。
    # 它回答的是「这张卡把 worker 跑死过几次」，达到上限就交给用户手动重试。
    lease_reclaims = Column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    # 自动退避的可见时刻（只有回收写）；NULL 当「一直可见」
    next_visible_at = Column(DateTime(timezone=True))
    # 用户手动触发的可见时刻（补全写、认领清），优先级高于 next_visible_at；
    # 老数据 NULL 同样当「一直可见」
    manual_next_visible_at = Column(DateTime(timezone=True))

    __table_args__ = (
        Index("ix_quiz_sets_notebook", "notebook_id"),
        Index("ix_quiz_sets_user", "user_id"),
        Index("ix_quiz_sets_status", "status"),
    )


class Quiz(Base):
    """题目：两张旧题库合并后的一张表，`set_id` 必填（题一定属于某套）。"""

    __tablename__ = "quizzes"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    set_id = Column(
        UuidCol,
        ForeignKey("quiz_sets.id", ondelete="CASCADE"),
        nullable=False,
    )
    # 这道题在套卡里的**逻辑位置**（`0 … requested_count-1`），不是「第几个被插入
    # 的」，也不是 created_at 或 id 顺序。可空只有一个正当来源：回滚到 R2 代码后旧
    # `_save_quiz` 会插不带位置的行（NOT NULL 会让回滚期间出题全挂）。迁移 020 会把
    # 老行回填满，NULL 是真实的第三态，由不变量 SQL 抓。
    slot = Column(Integer, nullable=True)
    question = Column(Text, nullable=False)
    correct_answer = Column(Text, nullable=False)
    # 这道题**实际**是什么题型（`single_choice` / `fill_blank` / `short_answer`，迁移
    # 030）。与 `quiz_sets.quiz_types`（这套「允许」哪些）是两件事：那个是生成前的
    # 输入，这个是生成时模型真正产出的那一个（`_coerce_quiz_type` 定型之后的值）。
    #
    # 为什么必须落列、不能在读时用 `options` 有无推导：`fill_blank` 与 `short_answer`
    # 都是 `options IS NULL`，推不出来；而且「按 `slot % len(quiz_types)` 轮转」隐含
    # 「这套的题型列表从没改过」，是隐式耦合。界面也靠它选渲染哪个作答控件。
    #
    # 没有 DEFAULT 是有意的：漏写这一列应该当场撞 NOT NULL，而不是静默记成选择题。
    quiz_type = Column(String(20), nullable=False)
    options = Column(JSONCol)
    difficulty = Column(String(10))
    # 模型给的解析（为什么这是正确答案）。只在**已作答**时对外返回：解析会说答案，
    # 作答前给就等于泄题（与 `correct_answer` 同一口径）。
    explanation = Column(Text)
    # 出题依据的材料片段（可空），两个数组按下标一一对应；凭常识出的题是 NULL
    source_chunk_ids = Column(JSONCol)
    source_pages = Column(JSONCol)
    # 这一题出自哪份文件、考的是哪个知识点。知识点行按套卡存
    # （quiz_set_knowledge_points），文件或知识点被删时只丢指向，题目留下。
    source_file_id = Column(
        UuidCol,
        ForeignKey("files.id", ondelete="SET NULL"),
        nullable=True,
    )
    knowledge_point_id = Column(
        UuidCol,
        ForeignKey("quiz_set_knowledge_points.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow_aware
    )
    updated_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow_aware
    )

    __table_args__ = (
        Index("ix_quizzes_set", "set_id"),
        Index("ix_quizzes_difficulty", "difficulty"),
        # 一个位置只有一道题。与 migrations/020 里 `CREATE UNIQUE INDEX` 同名：
        # 旧库跑迁移、新库 create_all 两条路径得到同一个索引名。
        # 它同时是「空位查询」（NOT EXISTS 走这个索引）与「撞槽」（ON CONFLICT）
        # 用的那一个索引——同一件事的两个方向，不另建。
        Index("ux_quizzes_set_slot", "set_id", "slot", unique=True),
        # 上界（slot < requested_count）给不了：CHECK 不能引用别的表，
        # 它由空位 SQL 的 generate_series(0, requested_count - 1) 保证。
        CheckConstraint(
            "slot IS NULL OR slot >= 0", name="quizzes_slot_non_negative"
        ),
    )


class QuizSetKnowledgePoint(Base):
    """一张套卡从勾选资料里提炼出的知识点（一题一点，同一个点最多 2 题）。

    只存提炼结果本身：`question_count` / `accuracy` 是派生值（每做一道题就变），
    写进表里必然陈旧，读时按 `GROUP BY knowledge_point_id` 算（设计文档 §3.3）。
    """

    __tablename__ = "quiz_set_knowledge_points"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    set_id = Column(
        UuidCol,
        ForeignKey("quiz_sets.id", ondelete="CASCADE"),
        nullable=False,
    )
    file_id = Column(
        UuidCol,
        ForeignKey("files.id", ondelete="CASCADE"),
        nullable=False,
    )
    # 页码只在 PDF 有意义；DOCX 没有页，恒为 NULL
    page = Column(Integer)
    # 这个知识点出自文件的第几节（0 起）。是**标签不是外键**：S4 重切之后它可能
    # 指向「第 3 节现在是别的内容」，但不会崩、不会丢行。
    # 薄弱节（services/quiz_generation_service._weak_sections）的聚合键就是
    # `(file_id, section_idx)`——没有它，答题历史和「节」之间没有任何连接。
    section_idx = Column(Integer)
    chapter = Column(String(200), nullable=False, default="未标注")
    point = Column(String(200), nullable=False)
    # 指向笔记本级的那一个点（P1）。**老行是 NULL**，读侧照旧读上面那几个冗余列；
    # 新行同时填它与冗余列（双写，见 services/file_points_service 的 `contributions`）。
    #
    # 为什么是 ON DELETE SET NULL 而不是 RESTRICT：共享点的 GC 会删掉「没有任何
    # 证据」的点，若这里是 RESTRICT，删文件 → 证据级联删 → 点变孤儿 → GC 删点会
    # 被这里挡住，一次删文件就变成 500。SET NULL 之后行的冗余列还在，详情页照旧
    # 显示章节与页码，丢的只是那条「指向哪一行」的指针。
    point_id = Column(
        UuidCol,
        ForeignKey("notebook_knowledge_points.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow_aware
    )

    __table_args__ = (Index("ix_quiz_set_knowledge_points_set", "set_id"),)


class MaterialQuiz(Base):
    """教材题库（**016 起只读**）：旧数据已搬进 quizzes，这里保留只为两件事。

    1. 迁移 016 的归档回填要读这两张表；新建库照旧要把它们建出来，否则迁移在
       全新库上跑不起来；
    2. 017 删表之前，谁想核对旧数据还能查。

    新代码一律不再写它：题目写 quizzes，套卡写 quiz_sets。
    """
    __tablename__ = "material_quiz"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    notebook_id = Column(
        UuidCol,
        ForeignKey("notebooks.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id = Column(String(255), nullable=False)  # JWT 里的 username
    question = Column(Text, nullable=False)
    correct_answer = Column(Text, nullable=False)
    # 选择题时是 ["A", "B", "C", "D"]；填空题时可为 NULL
    options = Column(JSONCol)
    difficulty = Column(
        String(10),
        nullable=True,
    )  # easy / medium / hard；生成时填充
    # 出题依据的材料片段（可空），两个数组按下标一一对应。凭常识出的题就是
    # NULL——空数组会被误读成「查过，没查到」。历史库由 migrations/015 补列。
    source_chunk_ids = Column(JSONCol)
    source_pages = Column(JSONCol)
    created_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow_aware
    )
    updated_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow_aware
    )

    __table_args__ = (
        Index("ix_material_quiz_notebook", "notebook_id"),
        Index("ix_material_quiz_difficulty", "difficulty"),
    )


class PastExamQuiz(Base):
    """往年试卷题库（**016 起只读**，保留理由同 MaterialQuiz）。"""
    __tablename__ = "past_exam_quiz"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    notebook_id = Column(
        UuidCol,
        ForeignKey("notebooks.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id = Column(String(255), nullable=False)
    question = Column(Text, nullable=False)
    correct_answer = Column(Text, nullable=False)
    options = Column(JSONCol)
    difficulty = Column(String(10), nullable=True)
    exam_name = Column(String(255))  # e.g. "2023年数据库系统原理期末"
    # 出处两列与 material_quiz 同义（见上）
    source_chunk_ids = Column(JSONCol)
    source_pages = Column(JSONCol)
    created_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow_aware
    )
    updated_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow_aware
    )

    __table_args__ = (
        Index("ix_past_exam_quiz_notebook", "notebook_id"),
        Index("ix_past_exam_quiz_difficulty", "difficulty"),
    )


class UserQuizHistory(Base):
    """用户做题历史：记录每一次尝试（包括重复作答）。

    16 之后新行只写 `quiz_id`（单 FK）与冗余的 `set_id`（按套统计正确率不用 JOIN），
    两个旧 FK 留空；旧行（016 回填过的）两者都有。约束是「三者至少有一个」，
    与迁移里的 user_quiz_history_has_quiz 一致。
    attempt_number 由后端自动计算，每次重做递增（不由前端传入）。

    024 起，「作答」与「判出对错」可以分开：`judge_status` 不是 `done` 的行
    `is_correct` 为 NULL，所有正确率统计都只认 `done` 的那些行。
    """
    __tablename__ = "user_quiz_history"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    # 新结构：题目与套卡的单一指向
    quiz_id = Column(
        UuidCol,
        ForeignKey("quizzes.id", ondelete="CASCADE"),
        nullable=True,
    )
    set_id = Column(
        UuidCol,
        ForeignKey("quiz_sets.id", ondelete="CASCADE"),
        nullable=True,
    )
    # 旧结构：016 保留不删，017 才删
    material_quiz_id = Column(
        UuidCol,
        ForeignKey("material_quiz.id", ondelete="CASCADE"),
        nullable=True,
    )
    past_exam_quiz_id = Column(
        UuidCol,
        ForeignKey("past_exam_quiz.id", ondelete="CASCADE"),
        nullable=True,
    )
    user_id = Column(String(255), nullable=False)
    notebook_id = Column(
        UuidCol,
        ForeignKey("notebooks.id", ondelete="CASCADE"),
        nullable=False,
    )
    # 答题内容
    user_answer = Column(Text, nullable=False)
    # 简答题可能没有可逐字比对的标准答案串（Q4 由模型读参考要点判卷），这时留 NULL
    correct_answer = Column(Text, nullable=True)
    # 结果：判卷是异步的，`pending` / `failed` 的行还没有对错，`is_correct` 为 NULL
    is_correct = Column(Boolean, nullable=True)
    # 判卷状态机：pending → done（判成）/ failed（判卷失败，可重判）。
    # 默认 'done' 就是 024 之前的老数据语义：那些行都是提交时当场判的，无「未判」态。
    # server_default 与 024 迁移的 `DEFAULT 'done'` 逐字一致：老库走迁移、新库走
    # create_all，两条路必须得到同一个默认值。
    judge_status = Column(
        String(10), nullable=False, default="done", server_default="done"
    )
    judge_reason = Column(Text, nullable=True)  # 判卷理由
    # 判卷三档（032）：`correct` / `partial` / `incorrect`。
    # **不能**从 `is_correct` 推：`partial` 落 `is_correct = false`，与 `incorrect` 同形，
    # 而读侧要按三档分叉（判对 / partial 不给参考答案，判错才给）。
    # 可空 = 这一行还没有结论（`judge_status` 是 `pending` / `failed`），不给 DEFAULT：
    # 一个默认值会把「没判出来」记成「答错了」。
    judge_verdict = Column(String(16), nullable=True)
    # 时间数据
    time_spent_seconds = Column(Integer, nullable=False)
    attempt_number = Column(Integer, nullable=False)  # 第 1、2、3... 次做
    created_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow_aware
    )

    __table_args__ = (
        # 三者至少一个：新行只写 quiz_id；旧行两个旧 FK 恰好一个非空；两个旧 FK
        # 同时非空仍被拒（这是旧 quiz_id_exactly_one 的原意）
        CheckConstraint(
            "quiz_id IS NOT NULL"
            " OR (material_quiz_id IS NOT NULL AND past_exam_quiz_id IS NULL)"
            " OR (material_quiz_id IS NULL AND past_exam_quiz_id IS NOT NULL)",
            name="user_quiz_history_has_quiz",
        ),
        Index("ix_user_quiz_history_user", "user_id"),
        Index("ix_user_quiz_history_quiz", "quiz_id"),
        Index("ix_user_quiz_history_set", "set_id"),
        Index("ix_user_quiz_history_material", "material_quiz_id"),
        Index("ix_user_quiz_history_exam", "past_exam_quiz_id"),
        Index("ix_user_quiz_history_created", "created_at"),
        # 新行的唯一性：旧唯一约束里两个旧 FK 全是 NULL 时 PG 认为互不相等，等于没有
        Index(
            "uq_user_quiz_history_quiz_attempt",
            "user_id",
            "quiz_id",
            "attempt_number",
            unique=True,
            postgresql_where=text("quiz_id IS NOT NULL"),
        ),
        UniqueConstraint(
            "user_id",
            "material_quiz_id",
            "past_exam_quiz_id",
            "attempt_number",
            name="uq_user_quiz_attempt",
        ),
    )


class QuizGenerationJob(Base):
    """旧生成任务（**016 起只读**）：字段与生命周期已经被 quiz_sets 完全取代。

    016 只做加法，所以表还在；本模型留着只为「删表之前还能读旧任务」。新代码
    一次都不写它——状态写两处而不一致，正是当初拆掉它的原因。
    """
    __tablename__ = "quiz_generation_job"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    notebook_id = Column(
        UuidCol,
        ForeignKey("notebooks.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id = Column(String(255), nullable=False)
    status = Column(
        String(20),
        nullable=False,
    )  # pending / in_progress / completed / failed
    # 请求体：{ count, difficulty, quiz_type }
    request_body = Column(JSONCol, nullable=False)
    total_requested = Column(Integer, nullable=False)
    total_generated = Column(Integer, nullable=False, default=0, server_default=text("0"))
    total_failed = Column(Integer, nullable=False, default=0, server_default=text("0"))
    error_message = Column(Text)
    # 本任务产出的题目 id（按生成顺序）。题目落在两张题库表里，没有回指 job 的列，
    # 进度接口要列出「这个任务出了哪几道」只能靠这里记一份；新建库由 create_all 建，
    # 已有库由 migrations/014_quiz_job_links.py 补列。
    quiz_ids = Column(
        JSONCol, nullable=False, default=list, server_default=text("'[]'")
    )
    created_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow_aware
    )
    completed_at = Column(DateTime(timezone=True))

    __table_args__ = (
        Index("ix_quiz_generation_job_notebook", "notebook_id"),
        Index("ix_quiz_generation_job_user", "user_id"),
    )


# ----------------------------------------------------------------------
# P1：知识点升到笔记本级（迁移 026）
#
# Q2 的形状是知识点按**文件**存（`file_knowledge_points` / `file_knowledge_extractions`
# 两张表，025 建）。它解决不了三件事：两份课件里的同一个概念是两条互不相认的行、出题
# 只能按文件覆盖、同一份文件在两本笔记本里的提炼状态会串。下面三张表把归属换成
# **笔记本**，文件降级成证据来源。
#
# 那两张旧表已经删了：`migrations/027_drop_file_knowledge_tables.py` 于 2026-11-27 在
# 共享库执行（删前两张都是 0 行），两个 ORM 类同一天从本文件移除。**别再建回来**：
# `create_all` 只建这里写着的表，重建等于把「Q2 是历史」这句话抹掉，读侧也多出两个
# 没有任何代码引用的表。
# ----------------------------------------------------------------------


class NotebookKnowledgePoint(Base):
    """笔记本级知识点：一个概念在一本笔记本里只有一行。

    唯一键是 `(notebook_id, point_key)`，**刻意不带节号**（与 `file_knowledge_points`
    的 `(file_id, section_key, point_key)` 相反）：这一层的语义就是「跨文件、跨节
    同名即同一概念」。代价是同形不同义（React 前端框架 / ReAct agent 范式）会被合并，
    处置写在施工单 §7.1：`name` 留第一次进来的写法，被合并掉的写法进 `aliases`，
    并记一条 `knowledge_point_merged` 日志——接受合并，但必须留痕。

    `point_key` 与 `name` 分两列：去重靠前者（归一化名），展示靠后者（原始写法）。
    """

    __tablename__ = "notebook_knowledge_points"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    notebook_id = Column(
        UuidCol,
        ForeignKey("notebooks.id", ondelete="CASCADE"),
        nullable=False,
    )
    # 归一化名（`_point_key`：全角转半角、大小写折叠、去空白与标点），只用来去重
    point_key = Column(String(200), nullable=False)
    # 原始写法（第一次提炼时模型的写法），展示用
    name = Column(String(200), nullable=False)
    # 被合并掉的其它写法。**NOT NULL 且默认 '[]'**：`jsonb || NULL` 返回 NULL，
    # 一旦允许 NULL，任何一次「合并」都会撞 NOT NULL 而不是留下别名
    aliases = Column(
        JSONCol, nullable=False, default=list, server_default=text("'[]'")
    )
    created_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow_aware
    )

    __table_args__ = (
        UniqueConstraint(
            "notebook_id",
            "point_key",
            name="uq_notebook_knowledge_points_notebook_key",
        ),
    )


class KnowledgePointEvidence(Base):
    """知识点的证据：这个点在哪些块 / 哪几道题里出现过（P1 只有课件证据，P2 加题目）。

    为什么单独一张表而不是在点上记 `file_id`：一个点可能同时出现在两份课件里，
    而「换证据」这件事是**按文件**做的（重新提炼一份文件只该动它自己的证据行）。
    一行一个 `(点, 块)`，重新提炼就是删掉这份文件的块对应的行再插回来。

    `chunk_id` 上的索引不是多余的：换证据那一步按 `chunk_id` 删，而外键列**不会**
    自动建索引，缺了它每次提炼都是全表扫。

    **两个目标列正好有且只有一个非空**（迁移 028 的 `ck_knowledge_point_evidence_one_target`）：
    课件证据指块，试卷证据指题。两列都空的行谁也解释不了「这个点从哪来」；两列都有值
    则是两个来源被合成一行，删任何一个目标都会连带删掉另一个的证据。

    `chunk_id` 因此是**可空**的：题目证据行没有块可指（题在页上，不在块里）。这一条
    必须与迁移一致——不然新库走 `create_all` 时 first 一次写题目证据就是 23502。
    """

    __tablename__ = "knowledge_point_evidence"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    point_id = Column(
        UuidCol,
        ForeignKey("notebook_knowledge_points.id", ondelete="CASCADE"),
        nullable=False,
    )
    chunk_id = Column(
        UuidCol,
        ForeignKey("chunks.id", ondelete="CASCADE"),
        nullable=True,
    )
    # 试卷证据：这道题在考这个点。重切删旧题时级联删掉映射行——这正是「重切必须
    # 同事务删 exam_classifications」那条约束存在的理由
    exam_question_id = Column(
        UuidCol,
        ForeignKey("exam_questions.id", ondelete="CASCADE"),
        nullable=True,
    )
    created_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow_aware
    )

    __table_args__ = (
        UniqueConstraint(
            "point_id", "chunk_id", name="uq_knowledge_point_evidence_point_chunk"
        ),
        # 同一道题对同一个点只该有一行（重标是「删了再插」）
        UniqueConstraint(
            "point_id",
            "exam_question_id",
            name="uq_knowledge_point_evidence_point_question",
        ),
        CheckConstraint(
            "(chunk_id IS NOT NULL) <> (exam_question_id IS NOT NULL)",
            name="ck_knowledge_point_evidence_one_target",
        ),
        Index("ix_knowledge_point_evidence_chunk", "chunk_id"),
        Index("ix_knowledge_point_evidence_question", "exam_question_id"),
    )


class ExamQuestion(Base):
    """试卷切出来的一道题（P2，迁移 028）。

    粒度是「小问」：`(number, sub_number)` 就是「第 3 题（第 2 问）」。整道大题没有
    小问时 `sub_number` 用 **0 不用 NULL**：`UNIQUE` 里 NULL 互不相同，用 NULL 会让
    重跑产生双份题，而 `ON CONFLICT` 也挡不住。

    `label` 是原始写法（「三、」/「三.」）：模型输出里没有这个字段（prompt 只问
    number/sub），所以写入时按大题号合成一个中文序号；留着这一列是为了将来模型真给了
    就能原样存下，不用再迁移一次。

    `page_from` / `page_to` 是页码区间：一道题的答案可能跨页（`9942df26` 大题三的
    (2) 就横跨 p3/p4），单个页号表达不了。
    """

    __tablename__ = "exam_questions"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    file_id = Column(
        UuidCol,
        ForeignKey("files.id", ondelete="CASCADE"),
        nullable=False,
    )
    number = Column(SmallInteger, nullable=False)
    label = Column(String(20), nullable=False)
    sub_number = Column(SmallInteger, nullable=False)
    stem = Column(Text, nullable=False)
    # 参考答案；试卷里没有答案段时是 NULL（不是空串：空串会被读成「有答案，内容是空」）
    answer = Column(Text)
    page_from = Column(SmallInteger, nullable=False)
    page_to = Column(SmallInteger, nullable=False)
    created_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow_aware
    )

    __table_args__ = (
        UniqueConstraint(
            "file_id",
            "number",
            "sub_number",
            name="uq_exam_questions_file_number_sub",
        ),
        Index("ix_exam_questions_file", "file_id"),
    )


class ExamPageExtraction(Base):
    """一份试卷的**逐页**切题状态与结果（P2，迁移 028）。

    主键是 `(file_id, page_number)`：一页一行，**每页一个事务**。这不是性能选择，是
    「续跑」成立的前提——只有状态没有结果时，进程被 kill 之后重启只补未完成的页，
    已完成页的题只存在死进程的内存里，最终题库是半卷而且布局写着 `by_question`，
    不报错、静默错。

    `questions` 存模型那一页输出的原始 `questions` 数组（不归一化）：合并时按 `(number, sub)`
    分组、字段级合并，任何一步改了口径都不必重跑模型。

    `status` 值域：`ok` / `empty` / `failed`。`retry_count >= 2` 之后不再重试
    （`RETRY_LIMIT`）——一页反复失败说明这页模型读不了，多试只是在烧钱。
    """

    __tablename__ = "exam_page_extractions"

    file_id = Column(
        UuidCol,
        ForeignKey("files.id", ondelete="CASCADE"),
        primary_key=True,
    )
    page_number = Column(SmallInteger, primary_key=True)
    status = Column(String(16), nullable=False)
    # questions / answers / mixed / other：整卷「全是答案页」时据此降级
    page_role = Column(String(16))
    questions = Column(JSONCol)
    retry_count = Column(
        SmallInteger, nullable=False, default=0, server_default=text("0")
    )
    extracted_at = Column(DateTime(timezone=True))
    error_message = Column(Text)


class ExamClassification(Base):
    """「这卷在这本笔记本里标过了」（P2，迁移 028）。

    **两个指纹**，任一变化就重标：

    - `points_fingerprint`：这本笔记本的知识点集合。新增一个点，旧题可能属于它
    - `questions_fingerprint`：这卷的题集（`count + max(created_at)`）。重切会删旧题、
      级联删掉映射行，但令牌行还在——只看点集的话「点集没变」会让触发查询认为已标过，
      新题永远不标，题目路径静默退化成页路径，直到点集变化为止

    `classified_count` / `unclassified_count` 是一次分类的结果计数：未归类比例高时
    接口据此给前端一行提示，不需要再查一遍映射。
    """

    __tablename__ = "exam_classifications"

    notebook_id = Column(
        UuidCol,
        ForeignKey("notebooks.id", ondelete="CASCADE"),
        primary_key=True,
    )
    file_id = Column(
        UuidCol,
        ForeignKey("files.id", ondelete="CASCADE"),
        primary_key=True,
    )
    points_fingerprint = Column(String(80), nullable=False)
    questions_fingerprint = Column(String(80), nullable=False)
    classified_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow_aware
    )
    classified_count = Column(SmallInteger, nullable=False, default=0)
    unclassified_count = Column(SmallInteger, nullable=False, default=0)


class NotebookKnowledgeExtraction(Base):
    """一份资料在**一本笔记本里**的提炼状态（主键是 `(notebook_id, file_id)`）。

    与 Q2 那张 `file_knowledge_extractions`（已由 027 删除）的唯一区别就是多了
    `notebook_id` 这一维：同一份文件被两本笔记本引用时，两本各有自己的状态、进度与
    重试次数。

    `chunks_fingerprint` 是本单新加的那一列，口径写死在
    `services/file_points_service._chunk_fingerprint()`（写侧读侧共用同一个函数，
    任何一侧自己写 SQL 都会造成「每读必重提」）。它的作用是把「文件变了」变成
    一个可判断的事实：指纹不一致（含 NULL）就一律重提，指纹一致才按 `status` 短路。
    """

    __tablename__ = "notebook_knowledge_extractions"

    notebook_id = Column(
        UuidCol,
        ForeignKey("notebooks.id", ondelete="CASCADE"),
        primary_key=True,
    )
    file_id = Column(
        UuidCol,
        ForeignKey("files.id", ondelete="CASCADE"),
        primary_key=True,
    )
    # 值域与 Q2 那张 `file_knowledge_extractions.status` 一致（那张表已删，值域由
    # `file_points_service` 的写侧收口），同样不建 CHECK（同 024 的理由：下一次状态
    # 变化不该再要一条迁移）
    status = Column(String(16), nullable=False)
    # NULL = 还没有一次完整成功的提炼（`ok` 的行才写它）
    extracted_at = Column(DateTime(timezone=True))
    batch_total = Column(
        SmallInteger, nullable=False, default=0, server_default=text("0")
    )
    batch_done = Column(
        SmallInteger, nullable=False, default=0, server_default=text("0")
    )
    truncated = Column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    retry_count = Column(
        SmallInteger, nullable=False, default=0, server_default=text("0")
    )
    # 见类 docstring：`{chunker_version}:{非空白块数}:{最大块号}`。NULL 只可能出现在
    # 026 没跑到位的库上，读侧把 NULL 当「不一致」处理（重提一次就补上）
    chunks_fingerprint = Column(String(80))
    error_message = Column(Text)

    __table_args__ = (
        # 读侧总按「这份文件在这本笔记本里的状态」取；删文件时的级联也走它
        Index("ix_notebook_knowledge_extractions_file", "file_id"),
    )


class AppSetting(Base):
    """运行时可改的配置（界面上填的模型地址 / key），优先级高于 .env。

    为什么是一张表而不是写回 .env：`.env` 是仓库外的本地文件，改它等于让程序
    去编辑一个它不该管的东西；而且容器里 `/app/.env` 可能只读。表跟着数据走，
    SQLite 与 PostgreSQL 都是同一条路径。

    **存的是明文。** 本地单人使用接受这一点；代价写在 `docs/STATUS.md`，要搬到
    别人机器上时先给库文件加密。接口层永远不回显值，只回「配了没有 + 末四位」。
    """

    __tablename__ = "app_settings"

    # 配置名（`chat_api_key` / `zhipu_api_key` / …）。**不是**任意键值存储：
    # 允许写哪些名字由 `services/settings_service.py` 的白名单决定。
    key = Column(String(64), primary_key=True)
    value = Column(Text, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
