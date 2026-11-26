from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, List, Optional, Sequence

if TYPE_CHECKING:  # 只用于类型标注：pdf_images 不依赖本模块，反向 import 会成环
    from parsers.pdf_images import PageImage

# 切法版本，写进 files.chunker_version。
# 1 = 老参数（800/100/300、任意字符处切）；2 = 结构化切分（400/0/120、标点对齐）。
# 老数据靠迁移 021 的库级 DEFAULT 1 天然是 1，读侧不需要按版本分支——这一列是给
# 「将来要重切 / 要按参数分组做 A/B」留的，不是今天的分支依据。
CHUNKER_VERSION = 2

# 切点等级，写在 ParsedChunk.metadata["split_level"] 里，便于统计「多少块是硬切的」。
SPLIT_PARAGRAPH = "\n\n"
SPLIT_NEWLINE = "\n"
SPLIT_SENTENCE = "。！？；"
SPLIT_CLAUSE = "，"
SPLIT_HARD = "hard"
SPLIT_END = "end"


@dataclass
class ParsedChunk:
    """单个文档切片"""
    content: str
    page_number: Optional[int] = None
    chunk_index: int = 0
    # 这一块属于文件的第几节（0 起，按文档顺序）。None = 这个格式没有结构。
    section_idx: Optional[int] = None
    # 这一节的路径，例如 "第3章 词法分析 > 3.1 词法分析程序"。None = 同上。
    heading_path: Optional[str] = None
    # split_level：这个块的右边界是靠哪一级分隔符定的（见上面 SPLIT_* 常量）
    metadata: dict = field(default_factory=dict)


@dataclass
class ParsedDocument:
    """解析后的完整文档"""
    title: str
    doc_type: str           # pdf / docx / md / markdown / txt
    file_path: str
    chunks: List[ParsedChunk] = field(default_factory=list)
    # 结构从哪来：heading（Markdown 的 #）/ outline（DOCX 的大纲级别）/ none
    structure_source: str = "none"
    chunker_version: int = CHUNKER_VERSION
    metadata: dict = field(default_factory=dict)
    # PDF 每页抽出来的图（字节在内存，落盘与写库在 parsers/ingestion.py）。
    # 非 PDF、抽图整体失败都是空列表。
    images: List["PageImage"] = field(default_factory=list)
    # 抽图版本：None = 没抽过（非 PDF / 整体失败），1 = 按 S2 的抽法抽过。
    # 与 chunks 无关，所以失败也写不清 0 和「没有图」的区别——这一列就是那个区别。
    image_extraction_version: Optional[int] = None

    @property
    def total_chunks(self) -> int:
        return len(self.chunks)

    @property
    def full_text(self) -> str:
        return "\n\n".join(c.content for c in self.chunks)


class BaseParser(ABC):
    """文档解析基类。

    切块参数只在这里定义一次，四种格式（PDF / DOCX / Markdown / TXT）共用：

    | 参数 | 值 | 为什么 |
    |---|---|---|
    | `CHUNK_SIZE` | 400 字 | 中文 1 字≈1 token；Chroma 实测 200–400 最稳，800 垫底 |
    | `MIN_CHUNK_SIZE` | 120 字 | 300 会把一个 200 字的节硬切碎 |
    | `CHUNK_OVERLAP` | 0 | 结构优先时重叠会污染节边界 |
    | `HARD_SPLIT_OVERLAP` | 50 字 | 只在「整段没有任何标点可切」时保留，别让硬切点后的内容两头不到 |

    切点按语义从强到弱逐级尝试（LangChain 递归分块的思路，分隔符换成中文）：

        "\\n\\n" → "\\n" → 。！？； → ， → 逐字符硬切

    0 重叠下切在句子中间是最贵的错误：那半句话里没有完整答案，模型只会答「资料里
    没有」。所以右边界一定**回退到最近的分隔符之后**，下一块的起点从这个边界推出来
    （不能用 `end`，否则中间那段文字永远进不了任何块）。
    """

    CHUNK_SIZE = 400
    CHUNK_OVERLAP = 0
    # 允许提前切分的最小长度。低于这个长度就宁可切在 CHUNK_SIZE 处，
    # 避免出现无意义的两三行碎片。
    MIN_CHUNK_SIZE = 120
    # 唯一的重叠：整段找不到任何分隔符、只能逐字符硬切时保留的字符数
    HARD_SPLIT_OVERLAP = 50

    SENTENCE_STOPS = SPLIT_SENTENCE
    CLAUSE_STOPS = SPLIT_CLAUSE

    @abstractmethod
    def parse(self, file_path: str) -> ParsedDocument:
        """解析文档，返回 ParsedDocument"""

    # ------------------------------------------------------------------
    # 切块
    # ------------------------------------------------------------------

    def _split_text(
        self, text: str, page_number: Optional[int] = None
    ) -> List[ParsedChunk]:
        """无结构路径：整段文本按顺序切块（PDF 逐页调用、TXT 整份调用）。"""
        return [
            ParsedChunk(
                content=piece,
                page_number=page_number,
                chunk_index=index,
                metadata={"split_level": level},
            )
            for index, (piece, level) in enumerate(self._chunk_spans(text))
        ]

    def _split_sections(
        self, sections: Sequence, page_number: Optional[int] = None
    ) -> List[ParsedChunk]:
        """有结构路径：每节各自切块，**块不跨节**。

        `sections` 只需要有 `.index`、`.heading_path`、`.text` 三个属性
        （`parsers.structure.Section`），所以这里不 import structure，避免
        循环依赖、也避免切块逻辑被结构提取的实现细节绑住。
        """
        chunks: List[ParsedChunk] = []
        for section in sections:
            for piece, level in self._chunk_spans(section.text):
                chunks.append(
                    ParsedChunk(
                        content=piece,
                        page_number=page_number,
                        chunk_index=len(chunks),
                        section_idx=section.index,
                        heading_path=section.heading_path or None,
                        metadata={"split_level": level},
                    )
                )
        return chunks

    def _chunk_spans(self, text: str) -> List[tuple[str, str]]:
        """把一段文本切成 [(正文, 切点等级)]。

        不丢内容的保证：下一块的起点就是本块的右边界。唯一的例外是逐字符硬切，
        那时回退 `HARD_SPLIT_OVERLAP` 个字符（这就是「重叠」的唯一用处）。
        """
        text = text.strip()
        if not text:
            return []

        pieces: List[tuple[str, str]] = []
        start = 0
        total = len(text)

        while start < total:
            end = min(start + self.CHUNK_SIZE, total)
            if end >= total:
                boundary, level = total, SPLIT_END
            else:
                boundary, level = self._split_point(text, start, end)

            piece = text[start:boundary].strip()
            if piece:
                pieces.append((piece, level))

            if boundary >= total:
                break
            # 只有逐字符硬切才带重叠；其余情况起点 = 右边界，一个字都不跳
            overlap = self.HARD_SPLIT_OVERLAP if level == SPLIT_HARD else self.CHUNK_OVERLAP
            start = max(boundary - overlap, start + 1)

        return pieces

    def _split_point(self, text: str, start: int, end: int) -> tuple[int, str]:
        """在 `[start + MIN_CHUNK_SIZE, end)` 里找右边界，返回 (边界, 等级)。

        从强到弱逐级尝试；某一级在窗口里找到了，就用它**最后一个**出现位置
        （不取第一个——取第一个会把块切得远小于 400，窗口后半截白白浪费）。
        """
        floor = min(start + self.MIN_CHUNK_SIZE, end)

        paragraph = text.rfind(SPLIT_PARAGRAPH, floor, end)
        if paragraph >= floor:
            return min(paragraph + 2, end), SPLIT_PARAGRAPH

        newline = text.rfind(SPLIT_NEWLINE, floor, end)
        if newline >= floor:
            return newline + 1, SPLIT_NEWLINE

        sentence = _rfind_any(text, self.SENTENCE_STOPS, floor, end)
        if sentence >= 0:
            return sentence + 1, SPLIT_SENTENCE

        clause = _rfind_any(text, self.CLAUSE_STOPS, floor, end)
        if clause >= 0:
            return clause + 1, SPLIT_CLAUSE

        return end, SPLIT_HARD


def _rfind_any(text: str, stops: str, floor: int, end: int) -> int:
    """在 `[floor, end)` 里倒着找第一个落在 `stops` 里的字符，返回下标或 -1。"""
    index = min(end, len(text)) - 1
    while index >= floor:
        if text[index] in stops:
            return index
        index -= 1
    return -1


def read_text_file(file_path: str) -> str:
    """读纯文本：先 UTF-8（含 BOM），解不出来再按 GBK 试一次。

    中文 Windows 上 .txt / .md 有相当比例是 GBK 存的。直接按 UTF-8 硬读会把整份
    文件变成替换字符，用户看到一堆 ``�`` 却没有任何报错——比抛异常更难查。
    """
    raw = Path(file_path).read_bytes()
    for encoding in ("utf-8-sig", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")
