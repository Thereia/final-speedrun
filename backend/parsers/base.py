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
    # 允许在段落边界提前切分的最小长度。
    # 低于这个长度就宁可硬切到 CHUNK_SIZE，避免出现无意义的短碎片。
    MIN_CHUNK_SIZE = 300
    # 切片起点向前对齐词边界的最大搜索长度（不得超过 CHUNK_OVERLAP）
    WORD_SNAP_LIMIT = 60

    @abstractmethod
    def parse(self, file_path: str) -> ParsedDocument:
        """解析文档，返回 ParsedDocument"""

    def _split_text(self, text: str, page_number: Optional[int] = None) -> List[ParsedChunk]:
        """按 CHUNK_SIZE 切分文本，相邻块保留 CHUNK_OVERLAP 字符重叠。

        优先在段落边界（双换行）切分；边界太靠前（会切出碎片）时退而找换行，
        再不行就硬切在 CHUNK_SIZE 处。

        两个必须守住的约束：
        - **不丢内容**：下一块的起点必须由本块的实际切点 boundary 推出，
          不能用 end。否则段落边界早于 end 时，(boundary, end-overlap)
          这段文字永远不会进入任何切片。
        - **不在尾部逐字回退**：到达文末即结束循环。若用统一公式推进，
         最后一块会让 start 回退 CHUNK_OVERLAP，然后每轮 +1，产出上百个
          逐字符缩短的垃圾切片，把向量索引污染成近重复噪声。
        """
        text = text.strip()
        if not text:
            return []

        chunks: List[ParsedChunk] = []
        start = 0
        chunk_index = 0
        total = len(text)

        while start < total:
            end = min(start + self.CHUNK_SIZE, total)

            if end >= total:
                boundary = total
            else:
                boundary = text.rfind("\n\n", start, end)
                if boundary - start < self.MIN_CHUNK_SIZE:
                    newline = text.rfind("\n", start, end)
                    boundary = (
                        newline
                        if newline - start >= self.MIN_CHUNK_SIZE
                        else end
                    )
                if boundary <= start:
                    boundary = end

            chunk_text = text[start:boundary].strip()
            if chunk_text:
                chunks.append(
                    ParsedChunk(
                        content=chunk_text,
                        page_number=page_number,
                        chunk_index=chunk_index,
                    )
                )
                chunk_index += 1

            if boundary >= total:
                break

            # 从实际切点回退 overlap，保证跨块上下文连续且不跳过任何内容
            start = max(boundary - self.CHUNK_OVERLAP, start + 1)
            start = self._snap_to_word(text, start, boundary)

        return chunks

    @staticmethod
    def _snap_to_word(text: str, start: int, boundary: int) -> int:
        """把切片起点向前挪到词/行边界，避免切片以半个词开头。

        只在 overlap 窗口内找边界，所以不会造成内容缺口——被跳过的部分
        本来就落在上一块里。
        """
        limit = min(start + BaseParser.WORD_SNAP_LIMIT, boundary)
        stops = " \n\t，。；：、"  # 空格 / 换行 / 制表 / 常见中文标点
        for i in range(start, limit):
            if text[i] in stops:
                return i + 1
        return start
