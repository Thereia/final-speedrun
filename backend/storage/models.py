from sqlalchemy import Column, String, Integer, DateTime, Text, Index, Boolean, ForeignKey
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import declarative_base
from pgvector.sqlalchemy import Vector
from datetime import datetime
import uuid

Base = declarative_base()


class Document(Base):
    """课程文档表"""
    __tablename__ = "documents"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(String(255), nullable=False, index=True)
    title = Column(String(500), nullable=False)
    doc_type = Column(String(50), nullable=False)  # pdf, docx
    file_path = Column(String(1000), nullable=False)
    category = Column(String(100))  # 课件/试卷/作业
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    extra = Column(JSONB)  # 课程名、学期等


class DocumentChunk(Base):
    """文档切片表（用于向量检索）"""
    __tablename__ = "document_chunks"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    document_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    user_id = Column(String(255), nullable=False, index=True)
    content = Column(Text, nullable=False)
    embedding = Column(Vector(2048))  # 智谱 embedding-3 维度
    chunk_index = Column(Integer, nullable=False)
    page_number = Column(Integer)
    extra = Column(JSONB)
    created_at = Column(DateTime, default=datetime.utcnow)
    
    __table_args__ = (
        # 注意：这里刻意不建向量索引。
        # 1) pgvector 的 ivfflat / hnsw 索引对 vector 类型上限是 2000 维，
        #    而智谱 embedding-3 是 2048 维，直接建会报
        #    "column cannot have more than 2000 dimensions for ivfflat index"。
        # 2) ivfflat 还要求表里先有数据（要先做 k-means 训练），建表时就创建本身也不对。
        # 当前数据量下走精确检索（seq scan + <=>）完全够用。
        # 数据量上来后的两条正路：
        #   a) 半精度索引，存储仍是 float32：
        #      CREATE INDEX ON document_chunks USING hnsw
        #        ((embedding::halfvec(2048)) halfvec_cosine_ops);
        #      （halfvec 上限 4000 维，这是 pgvector 官方推荐的 >2000 维做法）
        #   b) 降维：embedding-3 支持 output dimensions，截到 1024 维再用普通索引
        Index('idx_chunks_user_doc', 'user_id', 'document_id'),
    )


class ConversationCheckpoint(Base):
    """LangGraph Checkpointer 持久化表"""
    __tablename__ = "conversation_checkpoints"
    
    thread_id = Column(String(255), primary_key=True)
    checkpoint_ns = Column(String(255), primary_key=True, default="")
    checkpoint_id = Column(String(255), primary_key=True)
    parent_checkpoint_id = Column(String(255))
    type = Column(String(50))
    checkpoint = Column(JSONB, nullable=False)
    extra = Column(JSONB)
    created_at = Column(DateTime, default=datetime.utcnow)
    
    __table_args__ = (
        Index('idx_checkpoints_thread', 'thread_id', 'checkpoint_ns'),
    )


class UserPreference(Base):
    """用户学习偏好表"""
    __tablename__ = "user_preferences"
    
    user_id = Column(String(255), primary_key=True)
    output_format = Column(String(500), default="一两行背景引入+公式+适用场景")
    example_quality_threshold = Column(Integer, default=70)  # 0-100
    depth = Column(String(20), default="detailed")  # brief/detailed/deep
    analogy_frequency = Column(Integer, default=0)
    comparison_frequency = Column(Integer, default=0)
    preferences_data = Column(JSONB)  # 扩展字段
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class User(Base):
    """账号表（密码只存 bcrypt 哈希）"""
    __tablename__ = "users"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    username = Column(String(100), nullable=False, unique=True, index=True)
    hashed_password = Column(String(255), nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class Session(Base):
    """对话会话表（会话归属某个用户）"""
    __tablename__ = "sessions"
    
    session_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    last_message_at = Column(DateTime, default=datetime.utcnow)
