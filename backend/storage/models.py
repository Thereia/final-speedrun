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


UuidCol = Uuid()
JSONCol = JSON().with_variant(JSONB(), "postgresql")


class EmbeddingVector(TypeDecorator):

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            from pgvector.sqlalchemy import Vector

            return dialect.type_descriptor(Vector(2048))
        return dialect.type_descriptor(JSON())


def _utcnow_aware() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"
    
    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    username = Column(String(100), nullable=False, unique=True, index=True)
    hashed_password = Column(String(255), nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)




class PreferenceDoc(Base):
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




class Notebook(Base):
    __tablename__ = "notebooks"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    user_id = Column(String(255), nullable=False)
    title = Column(String(200), nullable=False)
    is_pinned = Column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    archived_at = Column(DateTime)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(
        DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False
    )
    last_message_at = Column(DateTime)

    __table_args__ = (Index("ix_notebooks_user", "user_id"),)


class DocumentFile(Base):
    __tablename__ = "files"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    user_id = Column(String(255), nullable=False)
    sha256 = Column(String(64), nullable=False)
    original_filename = Column(String(500), nullable=False)
    doc_type = Column(String(20), nullable=False)
    category = Column(
        String(16), nullable=False, default="material", server_default="material"
    )
    file_path = Column(String(1000), nullable=False)
    size = Column(BigInteger, nullable=False)
    chunker_version = Column(
        SmallInteger, nullable=False, default=1, server_default="1"
    )
    structure_source = Column(String(16))
    image_extraction_version = Column(SmallInteger)
    exam_layout = Column(String(16))
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "user_id", "sha256", "category", name="uq_files_user_sha_category"
        ),
        Index("ix_files_user", "user_id"),
    )


class Chunk(Base):
    __tablename__ = "chunks"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    file_id = Column(
        UuidCol,
        ForeignKey("files.id", ondelete="CASCADE"),
        nullable=False,
    )
    chunk_index = Column(Integer, nullable=False)
    content = Column(Text, nullable=False)
    embedding = Column(EmbeddingVector)
    page_number = Column(Integer)
    section_idx = Column(Integer)
    heading_path = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (Index("ix_chunks_file", "file_id"),)


class PageImage(Base):

    __tablename__ = "page_images"

    file_id = Column(
        UuidCol,
        ForeignKey("files.id", ondelete="CASCADE"),
        primary_key=True,
    )
    page_number = Column(Integer, primary_key=True)
    image_index = Column(SmallInteger, primary_key=True)
    width = Column(SmallInteger, nullable=False)
    height = Column(SmallInteger, nullable=False)
    source_width = Column(Integer, nullable=False)
    source_height = Column(Integer, nullable=False)
    bytes = Column(Integer, nullable=False)
    ext = Column(String(10), nullable=False)
    source = Column(String(16), nullable=False)

    __table_args__ = (
        Index("ix_page_images_file", "file_id", "page_number"),
    )


class NotebookFile(Base):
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
    is_enabled = Column(Boolean, default=True, nullable=False, server_default=text("true"))
    added_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("notebook_id", "file_id", name="uq_notebook_file"),
        Index("ix_nf_file", "file_id"),
    )


from domain import (  # noqa: E402  (放在模型定义附近便于就近阅读)
    MESSAGE_STATUS_FAILED,
    MESSAGE_STATUS_INTERRUPTED,
    MESSAGE_STATUS_OK,
    RUN_STATUS_COMPLETED,
    RUN_STATUS_FAILED,
    RUN_STATUS_INTERRUPTED,
)


class Message(Base):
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
    stages = Column(JSONCol)
    selected_tools = Column(JSONCol)
    file_ids = Column(JSONCol)
    status = Column(
        String(16),
        nullable=False,
        default=MESSAGE_STATUS_OK,
        server_default=text("'ok'"),
    )
    error_code = Column(String(32))
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (Index("ix_messages_notebook", "notebook_id", "created_at"),)


class GenerationRun(Base):
    __tablename__ = "generation_runs"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    notebook_id = Column(
        UuidCol,
        ForeignKey("notebooks.id", ondelete="CASCADE"),
        nullable=False,
    )
    message_id = Column(UuidCol, unique=True)
    status = Column(String(16), nullable=False)
    error_code = Column(String(32))
    attempt_no = Column(Integer, nullable=False, default=1, server_default=text("1"))
    step_count = Column(Integer, nullable=False, default=1, server_default=text("1"))
    first_token_ms = Column(Integer)
    total_ms = Column(Integer)
    frame_count = Column(Integer)
    created_at = Column(
        DateTime,
        nullable=False,
        default=datetime.utcnow,
        server_default=text("CURRENT_TIMESTAMP"),
    )




class QuizSet(Base):

    __tablename__ = "quiz_sets"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    notebook_id = Column(
        UuidCol,
        ForeignKey("notebooks.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id = Column(String(255), nullable=False)
    title = Column(String(200), nullable=False)
    source = Column(String(20), nullable=False)
    source_file_ids = Column(JSONCol)
    topic = Column(String(200))
    quiz_types = Column(
        JSONCol, nullable=False, server_default=text("""'["single_choice","fill_blank"]'""")
    )
    difficulty = Column(String(10), nullable=True)
    requested_count = Column(Integer, nullable=False)
    generated_count = Column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    failed_count = Column(Integer, nullable=False, default=0, server_default=text("0"))
    status = Column(String(20), nullable=False)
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
    heartbeat_at = Column(DateTime(timezone=True))
    owner = Column(String(80))
    lease_token = Column(BigInteger, nullable=False, default=0, server_default=text("0"))
    lease_expires_at = Column(DateTime(timezone=True))
    lease_reclaims = Column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    next_visible_at = Column(DateTime(timezone=True))
    manual_next_visible_at = Column(DateTime(timezone=True))

    __table_args__ = (
        Index("ix_quiz_sets_notebook", "notebook_id"),
        Index("ix_quiz_sets_user", "user_id"),
        Index("ix_quiz_sets_status", "status"),
    )


class Quiz(Base):

    __tablename__ = "quizzes"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    set_id = Column(
        UuidCol,
        ForeignKey("quiz_sets.id", ondelete="CASCADE"),
        nullable=False,
    )
    slot = Column(Integer, nullable=True)
    question = Column(Text, nullable=False)
    correct_answer = Column(Text, nullable=False)
    quiz_type = Column(String(20), nullable=False)
    options = Column(JSONCol)
    difficulty = Column(String(10))
    explanation = Column(Text)
    source_chunk_ids = Column(JSONCol)
    source_pages = Column(JSONCol)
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
        Index("ux_quizzes_set_slot", "set_id", "slot", unique=True),
        CheckConstraint(
            "slot IS NULL OR slot >= 0", name="quizzes_slot_non_negative"
        ),
    )


class QuizSetKnowledgePoint(Base):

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
    page = Column(Integer)
    section_idx = Column(Integer)
    chapter = Column(String(200), nullable=False, default="未标注")
    point = Column(String(200), nullable=False)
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
    __tablename__ = "material_quiz"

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
    difficulty = Column(
        String(10),
        nullable=True,
    )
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
    exam_name = Column(String(255))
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
    __tablename__ = "user_quiz_history"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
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
    user_answer = Column(Text, nullable=False)
    correct_answer = Column(Text, nullable=True)
    is_correct = Column(Boolean, nullable=True)
    judge_status = Column(
        String(10), nullable=False, default="done", server_default="done"
    )
    judge_reason = Column(Text, nullable=True)
    judge_verdict = Column(String(16), nullable=True)
    time_spent_seconds = Column(Integer, nullable=False)
    attempt_number = Column(Integer, nullable=False)
    created_at = Column(
        DateTime(timezone=True), nullable=False, default=_utcnow_aware
    )

    __table_args__ = (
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
    )
    request_body = Column(JSONCol, nullable=False)
    total_requested = Column(Integer, nullable=False)
    total_generated = Column(Integer, nullable=False, default=0, server_default=text("0"))
    total_failed = Column(Integer, nullable=False, default=0, server_default=text("0"))
    error_message = Column(Text)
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




class NotebookKnowledgePoint(Base):

    __tablename__ = "notebook_knowledge_points"

    id = Column(UuidCol, primary_key=True, default=uuid.uuid4)
    notebook_id = Column(
        UuidCol,
        ForeignKey("notebooks.id", ondelete="CASCADE"),
        nullable=False,
    )
    point_key = Column(String(200), nullable=False)
    name = Column(String(200), nullable=False)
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

    __tablename__ = "exam_page_extractions"

    file_id = Column(
        UuidCol,
        ForeignKey("files.id", ondelete="CASCADE"),
        primary_key=True,
    )
    page_number = Column(SmallInteger, primary_key=True)
    status = Column(String(16), nullable=False)
    page_role = Column(String(16))
    questions = Column(JSONCol)
    retry_count = Column(
        SmallInteger, nullable=False, default=0, server_default=text("0")
    )
    extracted_at = Column(DateTime(timezone=True))
    error_message = Column(Text)


class ExamClassification(Base):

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
    status = Column(String(16), nullable=False)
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
    chunks_fingerprint = Column(String(80))
    error_message = Column(Text)

    __table_args__ = (
        Index("ix_notebook_knowledge_extractions_file", "file_id"),
    )


class AppSetting(Base):

    __tablename__ = "app_settings"

    key = Column(String(64), primary_key=True)
    value = Column(Text, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
