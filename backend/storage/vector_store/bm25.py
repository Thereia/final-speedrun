"""关键词腿：内存 BM25 与 RRF 融合。

**为什么要有这一路**：纯向量检索在高维空间里会出现「hubness」——少数碎片跟什么查询都
相似，于是永远占着前几名。实测本仓 966 块里，`correct operation` 一个块就挤进了 438 个
查询中 287 个的前 5，4 个碎块合计占掉 35% 的前排名额。关键词腿靠字面重合打分，这类
碎片与查询零重合，自然垫底。

**为什么融合用 RRF 而不是加权求和**：余弦相似度和 BM25 分数不在同一个量纲上，直接相加
没有意义（BM25 无上界，余弦 0–1）。RRF 只看名次：`分数 = Σ 1/(k + 排名)`，与量纲无关。

**中文为什么用字符二元组而不是分词**：仓库里没有分词器，为一个检索腿引入 jieba 不值得。
二元组（“有界缓冲区” → 有界/界缓/缓冲/冲区）在短块上的召回够用，代价是词表变大。
这是权衡，不是最优解——真要上分词，换掉 `tokenize` 一个函数即可。
"""

from __future__ import annotations

import math
import re
from typing import Any, Hashable, Sequence

CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")
WORD = re.compile(r"[a-z0-9]+")

# BM25 参数。`B = 1.0` 是**全额**长度归一，不是常见的 0.75：
# 这批数据里 23% 的块不到 100 字，而它们正是要压掉的碎块；默认值会让短块在命中时
# 得分虚高，等于换个地方犯同样的错。
K1 = 1.2
B = 1.0

# RRF 的平滑常数，取论文默认值
RRF_K = 60

# 每一路内部取多少条候选再融合。5 是最终条数，50 给融合留出纠错余地：
# 实测正确答案有 80.2% 落在向量前 50 里，只取 5 就没得选了。
CANDIDATE_DEPTH = 50


def tokenize(text: str) -> list[str]:
    """英文按词、中文按字符二元组。单字中文单独成词（“锁”这种）。"""
    lowered = (text or "").lower()
    tokens = WORD.findall(lowered)
    for run in CJK_RUN.findall(lowered):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


class Bm25Index:
    """一小组文档上的内存 BM25。建索引 O(总词数)，一次查询 O(命中的倒排项)。

    只服务「一个笔记本」这个量级（实测语料 966 块、平均 55 个 token）；再大就该换成
    数据库侧的全文索引，那时候 SQL 双方言的问题会重新冒出来。
    """

    def __init__(self, documents: Sequence[str]) -> None:
        self.n = len(documents)
        self.lengths: list[int] = []
        self.postings: dict[str, list[tuple[int, int]]] = {}
        for index, document in enumerate(documents):
            tokens = tokenize(document)
            self.lengths.append(len(tokens))
            counts: dict[str, int] = {}
            for token in tokens:
                counts[token] = counts.get(token, 0) + 1
            for token, freq in counts.items():
                self.postings.setdefault(token, []).append((index, freq))
        self.avg_len = (sum(self.lengths) / self.n) if self.n else 0.0

    def search(self, query: str, limit: int) -> list[tuple[int, float]]:
        """返回 `(文档下标, 分数)`，按分数降序。零命中的文档不出现（这是排序，不是过滤：
        它在另一路里仍然有分）。"""
        if not self.n:
            return []
        scores: dict[int, float] = {}
        for token in set(tokenize(query)):
            postings = self.postings.get(token)
            if not postings:
                continue
            df = len(postings)
            idf = math.log(1 + (self.n - df + 0.5) / (df + 0.5))
            for index, freq in postings:
                norm = K1 * (1 - B + B * self.lengths[index] / (self.avg_len or 1))
                scores[index] = scores.get(index, 0.0) + idf * freq * (K1 + 1) / (freq + norm)
        ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
        return ranked[:limit]


def rrf_fuse(legs: Sequence[Sequence[Hashable]]) -> list[Hashable]:
    """把若干路「按名次排好的 id 列表」融成一个顺序。只看名次，不看原始分数。"""
    scores: dict[Hashable, float] = {}
    for leg in legs:
        for rank, key in enumerate(leg, start=1):
            scores[key] = scores.get(key, 0.0) + 1.0 / (RRF_K + rank)
    return [key for key, _ in sorted(scores.items(), key=lambda kv: (-kv[1], str(kv[0])))]
