"""Independent metadata-aware BM25 experiment index.

The production/content-only BM25 implementation is deliberately left untouched.
This module reuses its content score and adds configured, auditable field matches.
"""

from __future__ import annotations

import re
import unicodedata
import hashlib
import json
from typing import Any, Iterable

from .bm25 import BM25Index


WEIGHTS = {"speaker": 1.0, "source_type": 0.5, "meeting_name": 0.5}
SOURCE_ALIASES = {
    "transcript": ("transcript", "转录", "真实转录"),
    "minutes": ("minutes", "纪要", "会议纪要"),
}
CONFIG_VERSION = "metadata-bm25-config-v1"
TOKENIZER_VERSION = "unicode-cjk-char-bigram-v1"
NORMALIZATION_RULE = "NFKC, trim, collapse whitespace, casefold"
SPEAKER_MATCH_RULE = "normalized full identifier with ASCII alnum/underscore boundaries"
MEETING_NAME_MATCH_RULE = "normalized complete meeting_name substring in normalized query"
RANKING_RULE = "total_score descending, chunk_id ascending"


def _canonical_hash(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def normalize(value: Any) -> str:
    if value is None:
        return ""
    value = unicodedata.normalize("NFKC", str(value)).strip()
    value = re.sub(r"\s+", " ", value)
    return value.casefold()


def _source_match(query: str, source_type: Any) -> bool:
    source = normalize(source_type)
    if not source:
        return False
    aliases = SOURCE_ALIASES.get(source, (source,))
    return any(normalize(alias) in query for alias in aliases)


def _identifier_match(query: str, identifier: Any) -> bool:
    value = normalize(identifier)
    if not value:
        return False
    # Treat underscores and digits as part of an identifier so Speaker_1 does
    # not match Speaker_10.  Chinese text has no ASCII word boundary issue.
    pattern = rf"(?<![a-z0-9_]){re.escape(value)}(?![a-z0-9_])"
    return re.search(pattern, query) is not None


class MetadataBM25Index:
    """BM25 content index plus independent exact metadata signals."""

    index_version = "metadata-bm25-v1"

    def __init__(self, chunks: Iterable[dict[str, Any]], *, weights: dict[str, float] | None = None):
        self.chunks = list(chunks)
        self.by_id = {c["chunk_id"]: c for c in self.chunks}
        self.weights = dict(WEIGHTS if weights is None else weights)
        self.content_index = BM25Index(self.chunks)
        self.config_fingerprint = _canonical_hash({
            "version": CONFIG_VERSION, "weights": self.weights,
            "source_aliases": SOURCE_ALIASES, "normalization": NORMALIZATION_RULE,
            "speaker_match": SPEAKER_MATCH_RULE, "meeting_name_match": MEETING_NAME_MATCH_RULE,
            "ranking": RANKING_RULE,
        })
        corpus_fingerprint = getattr(self, "corpus_fingerprint", None)
        self.index_fingerprint = _canonical_hash({
            "corpus_fingerprint": corpus_fingerprint,
            "content_tokens": self.content_index.tokens,
            "metadata_fields": [
                {"chunk_id": c["chunk_id"], "speaker_id": normalize(c.get("speaker_id")),
                 "source_type": normalize(c.get("source_type")),
                 "meeting_name": normalize(c.get("meeting_name"))}
                for c in sorted(self.chunks, key=lambda item: item["chunk_id"])
            ],
            "tokenizer": {"id": TOKENIZER_VERSION, "implementation": self.content_index.config},
        })

    def bind_corpus_fingerprint(self, corpus_fingerprint: str) -> None:
        """Bind the verified frozen corpus identity and recompute index identity."""
        self.corpus_fingerprint = corpus_fingerprint
        self.index_fingerprint = _canonical_hash({
            "corpus_fingerprint": corpus_fingerprint,
            "content_tokens": self.content_index.tokens,
            "metadata_fields": [
                {"chunk_id": c["chunk_id"], "speaker_id": normalize(c.get("speaker_id")),
                 "source_type": normalize(c.get("source_type")),
                 "meeting_name": normalize(c.get("meeting_name"))}
                for c in sorted(self.chunks, key=lambda item: item["chunk_id"])
            ],
            "tokenizer": {"id": TOKENIZER_VERSION, "implementation": self.content_index.config},
        })

    def _flags(self, query: str, chunk: dict[str, Any]) -> dict[str, int]:
        q = normalize(query)
        meeting_name = normalize(chunk.get("meeting_name"))
        return {
            "speaker_exact_match": int(_identifier_match(q, chunk.get("speaker_id"))),
            "source_type_exact_match": int(_source_match(q, chunk.get("source_type"))),
            "meeting_name_exact_match": int(bool(meeting_name) and meeting_name in q),
        }

    def search(self, query: str, *, meeting_id: str | None = None, top_k: int = 5) -> list[dict[str, Any]]:
        allowed = [c for c in self.chunks if meeting_id is None or c.get("meeting_id") == meeting_id]
        if not allowed or top_k <= 0:
            return []
        # Ask the unchanged content-only index for every filtered candidate so metadata
        # scoring cannot be biased by the old top_k cutoff.
        base = self.content_index.search(query, meeting_id=meeting_id, top_k=len(allowed))
        rows = []
        for item in base:
            source_chunk = self.by_id[item["chunk_id"]]
            # BM25 returns a deliberately small result shape. Restore every
            # frozen metadata field before scoring and writing the experiment.
            item = {**source_chunk, **item}
            flags = self._flags(query, source_chunk)
            additions = {
                "speaker_bonus": self.weights["speaker"] * flags["speaker_exact_match"],
                "source_type_bonus": self.weights["source_type"] * flags["source_type_exact_match"],
                "meeting_name_bonus": self.weights["meeting_name"] * flags["meeting_name_exact_match"],
            }
            content_score = float(item.get("bm25_score", 0.0))
            row = dict(item)
            row.update({
                "content_bm25_score": content_score,
                **flags,
                **additions,
                "total_score": content_score + sum(additions.values()),
                "metadata_fields_used": ["speaker_id", "source_type", "meeting_name"],
            })
            rows.append(row)
        rows.sort(key=lambda r: (-r["total_score"], r["chunk_id"]))
        for rank, row in enumerate(rows[:top_k], 1):
            row["rank"] = rank
        return rows[:top_k]

