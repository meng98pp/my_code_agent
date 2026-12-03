"""本机 BM25：拉丁 token + CJK 1/2-gram。无向量库。"""

from __future__ import annotations

import math
import re
from collections import Counter, OrderedDict
from dataclasses import dataclass

from my_code_agent.interfaces.memory_types import MemoryHeader

CHUNK_BODY_BYTES = 2048
BM25_K1 = 1.5
BM25_B = 0.75
LRU_SIZE = 30
SEARCH_K = 20

_LATIN = re.compile(r"[a-z0-9_]+", re.I)
_CJK = re.compile(r"[\u4e00-\u9fff]")


def tokenize(text: str) -> list[str]:
    lowered = (text or "").lower()
    tokens = [item.lower() for item in _LATIN.findall(lowered)]
    chars = _CJK.findall(lowered)
    tokens.extend(chars)
    tokens.extend(chars[i] + chars[i + 1] for i in range(len(chars) - 1))
    return tokens


@dataclass
class MemoryDoc:
    filename: str
    tokens: list[str]
    tf: Counter
    length: int


class MemoryIndex:
    def __init__(self) -> None:
        self._sig: tuple | None = None
        self._docs: list[MemoryDoc] = []
        self._by_name: dict[str, MemoryDoc] = {}
        self._df: Counter = Counter()
        self._avgdl: float = 0.0
        self._lru: OrderedDict[str, None] = OrderedDict()

    def ensure(self, headers: list[MemoryHeader]) -> None:
        sig = tuple((header.filename, header.mtime) for header in headers)
        if sig == self._sig:
            return
        self._rebuild(headers, sig)

    def build_from_texts(self, items: list[tuple[str, str]]) -> None:
        docs = [self._make_doc(name, text) for name, text in items]
        self._install(docs, sig=tuple((name, 0) for name, _ in items))

    def search(self, query: str, k: int = SEARCH_K) -> list[str]:
        q_tokens = tokenize(query)
        if not q_tokens or not self._docs:
            return []
        scores: dict[str, float] = {}
        n = len(self._docs)
        q_tf = Counter(q_tokens)
        for doc in self._docs:
            score = 0.0
            for term, qf in q_tf.items():
                tf = doc.tf.get(term, 0)
                if not tf:
                    continue
                df = self._df.get(term, 0)
                idf = math.log((n - df + 0.5) / (df + 0.5) + 1.0)
                denom = tf + BM25_K1 * (1 - BM25_B + BM25_B * doc.length / (self._avgdl or 1))
                score += idf * (tf * (BM25_K1 + 1) / denom) * qf
            if doc.filename in self._lru:
                score *= 1.08
            if score > 0:
                scores[doc.filename] = score
        ranked = sorted(scores, key=scores.get, reverse=True)[:k]  # type: ignore[arg-type]
        for name in ranked:
            self._touch_lru(name)
        return ranked

    def _rebuild(self, headers: list[MemoryHeader], sig: tuple) -> None:
        docs = [self._make_doc(header.filename, self._blob(header)) for header in headers]
        self._install(docs, sig)

    def _install(self, docs: list[MemoryDoc], sig: tuple) -> None:
        self._docs = docs
        self._by_name = {doc.filename: doc for doc in docs}
        self._df = Counter()
        for doc in docs:
            self._df.update(set(doc.tokens))
        total = sum(doc.length for doc in docs)
        self._avgdl = (total / len(docs)) if docs else 0.0
        self._sig = sig
        for name in list(self._lru):
            if name not in self._by_name:
                self._lru.pop(name, None)

    def _touch_lru(self, filename: str) -> None:
        self._lru.pop(filename, None)
        self._lru[filename] = None
        while len(self._lru) > LRU_SIZE:
            self._lru.popitem(last=False)

    def _make_doc(self, filename: str, text: str) -> MemoryDoc:
        tokens = tokenize(text)
        return MemoryDoc(
            filename=filename,
            tokens=tokens,
            tf=Counter(tokens),
            length=max(len(tokens), 1),
        )

    def _blob(self, header: MemoryHeader) -> str:
        parts = [header.filename, header.name, header.description]
        try:
            body = header.path.read_text(encoding="utf-8")
        except OSError:
            body = ""
        raw = body.encode("utf-8")[:CHUNK_BODY_BYTES]
        parts.append(raw.decode("utf-8", errors="ignore"))
        return "\n".join(parts)
