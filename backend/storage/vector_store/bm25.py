
from __future__ import annotations

import math
import re
from typing import Any, Hashable, Sequence

CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")
WORD = re.compile(r"[a-z0-9]+")

K1 = 1.2
B = 1.0

RRF_K = 60

CANDIDATE_DEPTH = 50


def tokenize(text: str) -> list[str]:
    lowered = (text or "").lower()
    tokens = WORD.findall(lowered)
    for run in CJK_RUN.findall(lowered):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


class Bm25Index:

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
    scores: dict[Hashable, float] = {}
    for leg in legs:
        for rank, key in enumerate(leg, start=1):
            scores[key] = scores.get(key, 0.0) + 1.0 / (RRF_K + rank)
    return [key for key, _ in sorted(scores.items(), key=lambda kv: (-kv[1], str(kv[0])))]
