"""BM25 lexical retriever over tenant-scoped KB chunks (see ADR 0003)."""
from __future__ import annotations

import math
import re
import uuid
from collections import Counter
from dataclasses import replace

from app.domain.models import Passage
from app.domain.ports import UnitOfWorkFactory

_TOKEN = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    "a an the and or but if of to in on for with at by from is are was were be been it this that "
    "i my me we you your our can could would should do does did not no how what why when where".split()
)


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOP and len(t) > 1]


def chunk_text(text: str, max_words: int = 120, overlap: int = 20) -> list[str]:
    """Split on paragraphs, then window long paragraphs with overlap so answers aren't cut mid-thought."""
    chunks: list[str] = []
    for para in (p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()):
        words = para.split()
        if len(words) <= max_words:
            chunks.append(para)
            continue
        step = max_words - overlap
        for start in range(0, len(words), step):
            chunks.append(" ".join(words[start:start + max_words]))
            if start + max_words >= len(words):
                break
    return chunks


class BM25Retriever:
    def __init__(self, uow_factory: UnitOfWorkFactory, k1: float = 1.5, b: float = 0.75):
        self._uow = uow_factory
        self.k1, self.b = k1, b

    def search(self, tenant_id: uuid.UUID, query: str, k: int) -> list[Passage]:
        with self._uow() as uow:
            corpus = uow.kb.all_chunks(tenant_id)  # tenant isolation enforced here
        q_terms = set(tokenize(query))
        if not corpus or not q_terms:
            return []
        docs = [tokenize(f"{p.title} {p.text}") for p in corpus]
        n = len(docs)
        avgdl = sum(map(len, docs)) / n or 1.0
        df = Counter(t for d in docs for t in set(d))
        scored: list[Passage] = []
        for p, d in zip(corpus, docs, strict=True):
            tf = Counter(d)
            score = 0.0
            for t in q_terms & tf.keys():
                idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
                score += idf * tf[t] * (self.k1 + 1) / (tf[t] + self.k1 * (1 - self.b + self.b * len(d) / avgdl))
            if score > 0:
                scored.append(replace(p, score=round(score, 4)))
        scored.sort(key=lambda p: p.score, reverse=True)
        return scored[:k]
