"""Retrieve evidence directly from one saved processing result.

The shared index publishes only the newest version. Historical questions must
never consult that index or expand neighbors from a different recording.
"""
from .bm25 import BM25Index
from .chunks import digest
from .hybrid import rrf_fuse
from .reranker import rerank


class VersionSearch:
    def __init__(self, meeting_id, name, task_id, segments, audio_task, service):
        self.meeting_id = meeting_id
        self.embedding = getattr(getattr(service, "index", None), "embedding", None)
        self.reranker = getattr(service, "reranker", None)
        self.docs = []
        for index, row in enumerate(segments):
            if not row.get("text", "").strip():
                continue
            timed = row.get("start") is not None
            doc = dict(chunk_id=digest([task_id, index, row["text"]]), meeting_id=meeting_id,
                       meeting_name=name, content=row["text"], source_version=task_id,
                       task_id=task_id, chunk_index=index, source_type="transcript" if timed else "text",
                       start_time=row.get("start"), end_time=row.get("end"),
                       line_start=row.get("line_start"), line_end=row.get("line_end"),
                       speaker_id=row.get("speaker_id"))
            if timed and audio_task:
                doc["audio_task_id"] = audio_task
            self.docs.append(doc)
        self.keyword = BM25Index(self.docs)
        self.vectors = None

    def search(self, query, meeting_id=None, top_k=5, **kwargs):
        if meeting_id != self.meeting_id:
            return []
        # A small meeting fits entirely in the evidence prompt, allowing the
        # model to connect decisions with the preceding discussion.
        if len(self.docs) <= 12 and sum(len(d["content"]) for d in self.docs) <= 8000:
            return self.docs
        depth = max(12, top_k * 2)
        lexical = self.keyword.search(query, top_k=depth)
        ranked = lexical
        if callable(self.embedding):
            import numpy as np
            if self.vectors is None:
                self.vectors = np.asarray(self.embedding([row["content"] for row in self.docs]))
            vector_scores = self.vectors @ np.asarray(self.embedding([query])[0])
            order = np.argsort(-vector_scores)[:depth]
            vector = [dict(self.docs[i], distance=float(1 - vector_scores[i])) for i in order]
            ranked = rrf_fuse(vector, lexical, self.docs)
        if self.reranker is not None:
            ranked = rerank(query, ranked[:depth], self.reranker)
        selected = {row["chunk_id"] for row in ranked[:top_k]}
        indices = {row["chunk_index"] for row in self.docs if row["chunk_id"] in selected}
        # Preserve neighboring turns for brief confirmations and split details.
        return [row for row in self.docs if any(abs(row["chunk_index"] - i) <= 1 for i in indices)]
