from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class ParsedChunk:
    """单个文档切片"""
    content: str
    page_number: Optional[int] = None
    chunk_index: int = 0
    metadata: dict = field(default_factory=dict)


@dataclass
class ParsedDocument:
    """解析后的完整文档"""
    title: str
    doc_type: str           # pdf / docx
    file_path: str
    chunks: List[ParsedChunk] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)

    @property
    def total_chunks(self) -> int:
        return len(self.chunks)

    @property
    def full_text(self) -> str:
        return "\n\n".join(c.content for c in self.chunks)


class BaseParser(ABC):
    """文档解析基类"""

    # 每块最大字符数，留一点余量给 Embedding API
    CHUNK_SIZE = 800
    # 相邻块重叠字符数（保证上下文连续）
    CHUNK_OVERLAP = 100

    @abstractmethod
    def parse(self, file_path: str) -> ParsedDocument:
        """解析文档，返回 ParsedDocument"""

    def _split_text(self, text: str, page_number: Optional[int] = None) -> List[ParsedChunk]:
        """
        按 CHUNK_SIZE 切分文本，相邻块保留 CHUNK_OVERLAP 字符重叠。
        优先在段落边界（双换行）切分，不满足时才硬切。
        """
        text = text.strip()
        if not text:
            return []

        chunks: List[ParsedChunk] = []
        start = 0
        chunk_index = 0

        while start < len(text):
            end = start + self.CHUNK_SIZE

            if end >= len(text):
                # 最后一块：直接到结尾
                chunk_text = text[start:]
            else:
                # 在 end 附近找最近的段落边界
                boundary = text.rfind("\n\n", start, end)
                if boundary == -1 or boundary <= start:
                    # 没有段落边界，退而找换行
                    boundary = text.rfind("\n", start, end)
                if boundary == -1 or boundary <= start:
                    # 完全没有换行，硬切
                    boundary = end
                chunk_text = text[start:boundary].strip()

            if chunk_text:
                chunks.append(ParsedChunk(
                    content=chunk_text,
                    page_number=page_number,
                    chunk_index=chunk_index,
                ))
                chunk_index += 1

            # 下一块起点后退 CHUNK_OVERLAP，确保跨块上下文
            next_start = (end if end < len(text) else len(text))
            start = max(start + 1, next_start - self.CHUNK_OVERLAP)

        return chunks
