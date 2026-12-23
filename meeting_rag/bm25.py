"""Deterministic, dependency-free BM25 over frozen meeting chunks."""

import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from functools import lru_cache


TOKENIZER_ID = "unicode-cjk-char-bigram-t2s-v1"
_TOKEN_RE = re.compile(r"[A-Za-z]+(?:_[A-Za-z0-9]+)*|[0-9]+(?:[./:-][0-9]+)*|[\u4e00-\u9fff]+")


@lru_cache(maxsize=1)
def _simplifier():
    try:
        from opencc import OpenCC
        return OpenCC("t2s")
    except ImportError:
        return None


def _fold_script(text):
    converter = _simplifier()
    return converter.convert(text) if converter is not None else text


def tokenize(text):
    """Keep identifiers/numbers intact, fold Traditional->Simplified, and add CJK bigrams."""
    tokens = []
    for match in _TOKEN_RE.finditer(_fold_script(text)):
        token = match.group(0).lower()
        tokens.append(token)
        if len(token) > 1 and all("\u4e00" <= char <= "\u9fff" for char in token):
            tokens.extend(token[index:index + 2] for index in range(len(token) - 1))
    return tokens


class BM25Index:
    def __init__(self, chunks, *, k1=1.5, b=0.75):
        if k1 <= 0 or not 0 <= b <= 1:
            raise ValueError("BM25 requires k1 > 0 and 0 <= b <= 1")
        self.chunks = list(chunks)
        self.by_id = {chunk["chunk_id"]: chunk for chunk in self.chunks}
        if len(self.by_id) != len(self.chunks):
            raise ValueError("duplicate chunk_id in BM25 corpus")
        self.k1, self.b = float(k1), float(b)
        self.tokens = {chunk["chunk_id"]: tokenize(chunk["content"]) for chunk in self.chunks}
        self.term_frequencies = {chunk_id: Counter(values) for chunk_id, values in self.tokens.items()}
        self.doc_lengths = {chunk_id: len(values) for chunk_id, values in self.tokens.items()}
        self.avgdl = sum(self.doc_lengths.values()) / len(self.chunks) if self.chunks else 0.0
        self.document_frequency = Counter()
        for values in self.term_frequencies.values():
            self.document_frequency.update(values.keys())
        self.postings = defaultdict(list)
        for chunk_id, values in self.term_frequencies.items():
            for term in values:
                self.postings[term].append(chunk_id)
        self.config = {
            "tokenizer": TOKENIZER_ID,
            "tokenizer_pattern": _TOKEN_RE.pattern,
            "k1": self.k1,
            "b": self.b,
            "ranking": ["bm25_score_descending", "chunk_id_ascending"],
            "document_count": len(self.chunks),
            "average_document_length": self.avgdl,
            "document_lengths": self.doc_lengths,
            "tokens": self.tokens,
        }
        self.index_fingerprint = hashlib.sha256(
            json.dumps(self.config, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

    def search(self, query, *, meeting_id=None, top_k=5):
        if top_k < 1:
            raise ValueError("top_k must be positive")
        allowed = [chunk for chunk in self.chunks if meeting_id is None or chunk["meeting_id"] == meeting_id]
        query_terms = sorted(set(tokenize(query)))
        scores = []
        n_docs = len(self.chunks)
        for chunk in allowed:
            chunk_id = chunk["chunk_id"]
            length = self.doc_lengths[chunk_id]
            score = 0.0
            for term in query_terms:
                tf = self.term_frequencies[chunk_id].get(term, 0)
                if not tf:
                    continue
                df = self.document_frequency[term]
                idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
                denominator = tf + self.k1 * (1.0 - self.b + self.b * length / self.avgdl)
                score += idf * (tf * (self.k1 + 1.0) / denominator)
            scores.append((chunk, score))
        scores.sort(key=lambda item: (-item[1], item[0]["chunk_id"]))
        results = []
        for rank, (chunk, score) in enumerate(scores[:top_k], 1):
            results.append({
                "chunk_id": chunk["chunk_id"], "meeting_id": chunk["meeting_id"],
                "content": chunk["content"], "source_type": chunk.get("source_type"),
                "speaker_id": chunk.get("speaker_id"), "start_time": chunk.get("start_time"),
                "end_time": chunk.get("end_time"), "bm25_score": float(score), "rank": rank,
            })
        return results
